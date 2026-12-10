import json

from flask import current_app

from models import PushSubscription, ResidentAccount, StaffNotification, User, db


STAFF_ROLES = ('admin', 'lgu_personnel')


def create_staff_notifications(
    event_type,
    resource_type,
    resource_id,
    title,
    message,
    is_emergency=False,
):
    recipients = User.query.filter(
        User.is_active.is_(True),
        User.role.in_(STAFF_ROLES),
    ).all()
    notifications = [
        StaffNotification(
            user_id=user.id,
            event_type=event_type,
            resource_type=resource_type,
            resource_id=resource_id,
            title=title,
            message=message,
            is_emergency=is_emergency,
        )
        for user in recipients
    ]
    db.session.add_all(notifications)
    db.session.flush()
    return notifications


def create_resident_notifications(event_type, operation_id, title, message, event_key):
    recipients = ResidentAccount.query.filter_by(is_active=True).all()
    if not recipients:
        return []

    recipient_ids = [account.id for account in recipients]
    existing_ids = {
        account_id
        for (account_id,) in db.session.query(StaffNotification.resident_account_id)
        .filter(
            StaffNotification.resident_account_id.in_(recipient_ids),
            StaffNotification.event_key == event_key,
        )
        .all()
    }
    notifications = [
        StaffNotification(
            resident_account_id=account.id,
            event_type=event_type,
            resource_type='evacuation_operation',
            resource_id=operation_id,
            event_key=event_key,
            title=title,
            message=message,
            is_emergency=False,
        )
        for account in recipients
        if account.id not in existing_ids
    ]
    db.session.add_all(notifications)
    db.session.flush()
    return notifications


from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor

_push_executor = ThreadPoolExecutor(max_workers=2, thread_name_prefix='evacway-push')


def _async_send_staff_push_notifications(app, notif_data):
    with app.app_context():
        public_key = app.config.get('VAPID_PUBLIC_KEY')
        private_key = app.config.get('VAPID_PRIVATE_KEY')
        subject = app.config.get('VAPID_CLAIMS_SUB')
        if not public_key or not private_key or not subject or not notif_data:
            return

        try:
            from pywebpush import WebPushException, webpush
        except ImportError:
            return

        frontend_url = (
            app.config.get('FRONTEND_URL_PUBLIC')
            or app.config.get('FRONTEND_URL')
            or app.config.get('APP_URL_PUBLIC')
            or 'http://localhost:5173'
        ).strip().rstrip('/')

        # Bulk-load recipients and subscriptions into plain dicts, then release the
        # DB connection BEFORE performing any external webpush HTTP calls so slow
        # push gateways never exhaust the SQLAlchemy connection pool.
        deliveries = []
        try:
            user_ids = {item['user_id'] for item in notif_data if item.get('user_id') is not None}
            if not user_ids:
                return

            active_users = {
                user_id: role
                for user_id, role in db.session.query(User.id, User.role)
                .filter(User.id.in_(user_ids), User.is_active.is_(True))
                .all()
            }
            if not active_users:
                return

            subs_by_user = defaultdict(list)
            for sub_id, sub_user_id, endpoint, p256dh, auth in (
                db.session.query(
                    PushSubscription.id,
                    PushSubscription.user_id,
                    PushSubscription.endpoint,
                    PushSubscription.p256dh,
                    PushSubscription.auth,
                )
                .filter(PushSubscription.user_id.in_(active_users.keys()))
                .all()
            ):
                subs_by_user[sub_user_id].append(
                    (
                        sub_id,
                        {
                            'endpoint': endpoint,
                            'keys': {
                                'p256dh': p256dh,
                                'auth': auth,
                            },
                        },
                    )
                )

            for item in notif_data:
                role = active_users.get(item['user_id'])
                if not role:
                    continue
                user_subs = subs_by_user.get(item['user_id'])
                if not user_subs:
                    continue

                dashboard = '/admin' if role == 'admin' else '/lgu'
                if item['resource_type'] == 'hazard_report':
                    tab = 'reports'
                elif item['resource_type'] in ('resident_registration', 'resident_account'):
                    tab = 'registrations'
                elif item['resource_type'] == 'resident_feedback':
                    tab = 'feedback'
                else:
                    tab = 'rescue'

                url = (
                    f"{frontend_url}{dashboard}?tab={tab}"
                    f"&notificationId={item['id']}"
                    f"&resourceType={item['resource_type'] or ''}"
                    f"&resourceId={item['resource_id'] if item['resource_id'] is not None else ''}"
                )
                payload = json.dumps({
                    'title': item['title'],
                    'body': item['message'],
                    'url': url,
                    'notificationId': item['id'],
                    'emergency': item['is_emergency'],
                    'resourceType': item['resource_type'],
                    'eventType': item.get('event_type'),
                })
                for sub_id, sub_info in user_subs:
                    deliveries.append((sub_id, sub_info, payload))
        finally:
            db.session.remove()

        if not deliveries:
            return

        expired_sub_ids = set()
        for sub_id, sub_info, payload in deliveries:
            try:
                webpush(
                    subscription_info=sub_info,
                    data=payload,
                    vapid_private_key=private_key,
                    vapid_claims={'sub': subject},
                    timeout=3,
                )
            except WebPushException as error:
                response = getattr(error, 'response', None)
                if response is not None and response.status_code in (404, 410):
                    expired_sub_ids.add(sub_id)
            except Exception:
                pass

        if expired_sub_ids:
            try:
                PushSubscription.query.filter(
                    PushSubscription.id.in_(expired_sub_ids)
                ).delete(synchronize_session=False)
                db.session.commit()
            except Exception:
                db.session.rollback()
            finally:
                db.session.remove()


def send_staff_push_notifications(notifications):
    if not notifications:
        return

    public_key = current_app.config.get('VAPID_PUBLIC_KEY')
    private_key = current_app.config.get('VAPID_PRIVATE_KEY')
    subject = current_app.config.get('VAPID_CLAIMS_SUB')
    if not public_key or not private_key or not subject:
        return

    notif_data = [
        {
            'id': n.id,
            'user_id': n.user_id,
            'event_type': n.event_type,
            'resource_type': n.resource_type,
            'resource_id': n.resource_id,
            'title': n.title,
            'message': n.message,
            'is_emergency': bool(n.is_emergency),
        }
        for n in notifications
    ]

    try:
        app = current_app._get_current_object()
        _push_executor.submit(_async_send_staff_push_notifications, app, notif_data)
    except Exception as e:
        current_app.logger.warning('Failed to submit push notification task: %s', e)


def _async_send_resident_operation_push_notifications(app, notif_data):
    with app.app_context():
        public_key = app.config.get('VAPID_PUBLIC_KEY')
        private_key = app.config.get('VAPID_PRIVATE_KEY')
        subject = app.config.get('VAPID_CLAIMS_SUB')
        if not public_key or not private_key or not subject or not notif_data:
            if notif_data:
                app.logger.error('Resident evacuation push is not configured; alerts were saved in-app only.')
            return

        try:
            from pywebpush import WebPushException, webpush
        except ImportError:
            app.logger.exception('Resident evacuation push could not load pywebpush.')
            return

        frontend_url = (
            app.config.get('FRONTEND_URL_PUBLIC')
            or app.config.get('FRONTEND_URL')
            or app.config.get('APP_URL_PUBLIC')
            or 'http://localhost:5173'
        ).strip().rstrip('/')
        deliveries = []
        try:
            resident_ids = {
                item['resident_account_id']
                for item in notif_data
                if item.get('resident_account_id') is not None
            }
            active_residents = {
                resident_id
                for (resident_id,) in db.session.query(ResidentAccount.id)
                .filter(
                    ResidentAccount.id.in_(resident_ids),
                    ResidentAccount.is_active.is_(True),
                )
                .all()
            } if resident_ids else set()
            if not active_residents:
                return

            subscriptions_by_resident = defaultdict(list)
            for sub_id, resident_id, endpoint, p256dh, auth in (
                db.session.query(
                    PushSubscription.id,
                    PushSubscription.resident_account_id,
                    PushSubscription.endpoint,
                    PushSubscription.p256dh,
                    PushSubscription.auth,
                )
                .filter(PushSubscription.resident_account_id.in_(active_residents))
                .all()
            ):
                subscriptions_by_resident[resident_id].append((
                    sub_id,
                    {
                        'endpoint': endpoint,
                        'keys': {'p256dh': p256dh, 'auth': auth},
                    },
                ))

            for item in notif_data:
                if item['resident_account_id'] not in active_residents:
                    continue
                payload = json.dumps({
                    'title': item['title'],
                    'body': item['message'],
                    'url': f'{frontend_url}/map',
                    'notificationId': item['id'],
                    'resourceType': 'evacuation_operation',
                    'eventType': item['event_type'],
                })
                for sub_id, subscription_info in subscriptions_by_resident.get(
                    item['resident_account_id'], []
                ):
                    deliveries.append((sub_id, subscription_info, payload))
        except Exception:
            app.logger.exception('Could not load resident evacuation push subscriptions.')
            return
        finally:
            db.session.remove()

        expired_subscription_ids = set()
        for sub_id, subscription_info, payload in deliveries:
            try:
                webpush(
                    subscription_info=subscription_info,
                    data=payload,
                    vapid_private_key=private_key,
                    vapid_claims={'sub': subject},
                    timeout=3,
                )
            except WebPushException as error:
                response = getattr(error, 'response', None)
                if response is not None and response.status_code in (404, 410):
                    expired_subscription_ids.add(sub_id)
                else:
                    app.logger.exception('Resident evacuation push delivery failed.')
            except Exception:
                app.logger.exception('Resident evacuation push delivery failed.')

        if expired_subscription_ids:
            try:
                PushSubscription.query.filter(
                    PushSubscription.id.in_(expired_subscription_ids)
                ).delete(synchronize_session=False)
                db.session.commit()
            except Exception:
                db.session.rollback()
                app.logger.exception('Could not remove expired resident push subscriptions.')
            finally:
                db.session.remove()


def send_resident_operation_push_notifications(notifications):
    if not notifications:
        return

    allowed_events = {
        'evacuation_opened',
        'evacuation_extended',
        'evacuation_closed',
    }
    notif_data = [
        {
            'id': item['id'],
            'resident_account_id': item['resident_account_id'],
            'event_type': item['event_type'],
            'title': item['title'],
            'message': item['message'],
        }
        for item in notifications
        if item.get('resource_type') == 'evacuation_operation'
        and item.get('event_type') in allowed_events
        and item.get('resident_account_id') is not None
    ]
    if not notif_data:
        return

    try:
        app = current_app._get_current_object()
        _push_executor.submit(_async_send_resident_operation_push_notifications, app, notif_data)
    except Exception:
        current_app.logger.exception('Failed to submit resident evacuation push task.')
