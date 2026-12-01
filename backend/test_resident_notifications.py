import unittest
import json
import sys
from datetime import datetime, timezone
from types import ModuleType, SimpleNamespace
from unittest.mock import Mock, patch

from flask import Flask

import routes.evacuation_centers as evacuation_routes
import routes.notifications as notification_routes
from models import ResidentAccount, db
from services import notifications as notification_service


class ResidentNotificationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = Flask(__name__)
        cls.app.config.update(
            TESTING=True,
            SQLALCHEMY_DATABASE_URI='sqlite://',
            SQLALCHEMY_TRACK_MODIFICATIONS=False,
        )
        db.init_app(cls.app)
        cls.app_context = cls.app.app_context()
        cls.app_context.push()

    @classmethod
    def tearDownClass(cls):
        cls.app_context.pop()

    def setUp(self):
        self.operation = SimpleNamespace(id=51, event_name='Storm Signal 3', extension_count=2)

    def dispatch_event(self, event_type, deadline=None):
        with (
            patch.object(evacuation_routes, 'create_resident_notifications', return_value=[]) as create,
            patch.object(evacuation_routes.db.session, 'commit'),
        ):
            evacuation_routes._send_resident_operation_notifications(
                [(event_type, self.operation, deadline)]
            )
        return create

    def test_open_event_uses_resident_copy_and_one_event_key(self):
        create = self.dispatch_event('evacuation_opened')

        self.assertEqual(create.call_args.kwargs['title'], 'Evacuation open')
        self.assertEqual(
            create.call_args.kwargs['message'],
            'Storm Signal 3: evacuation is now open. Open EvacWay to find your center.',
        )
        self.assertEqual(create.call_args.kwargs['event_key'], 'evacuation:51:opened')

    def test_extended_event_formats_naive_schedule_time_as_manila(self):
        create = self.dispatch_event(
            'evacuation_extended', datetime(2026, 12, 1, 9, 30)
        )

        self.assertEqual(create.call_args.kwargs['title'], 'Evacuation extended')
        self.assertEqual(
            create.call_args.kwargs['message'],
            'Storm Signal 3: now open until December 01, 2026 at 09:30 AM.',
        )
        self.assertIn('extended:2:20261201T0930', create.call_args.kwargs['event_key'])

    def test_extended_event_converts_aware_time_to_manila(self):
        create = self.dispatch_event(
            'evacuation_extended', datetime(2026, 12, 1, 1, 30, tzinfo=timezone.utc)
        )

        self.assertIn('December 01, 2026 at 09:30 AM', create.call_args.kwargs['message'])

    def test_operation_cutoff_uses_the_later_of_schedule_and_extension(self):
        operation = SimpleNamespace(
            cutoff_date=datetime(2026, 12, 1).date(),
            cutoff_time='18:00',
            extended_until=datetime(2026, 12, 2, 0, 0, tzinfo=timezone.utc),
        )

        self.assertEqual(
            evacuation_routes._operation_cutoff_datetime(operation),
            datetime(2026, 12, 2, 8, 0),
        )

    def test_closed_event_uses_requested_copy(self):
        create = self.dispatch_event('evacuation_closed')

        self.assertEqual(create.call_args.kwargs['title'], 'Evacuation closed')
        self.assertEqual(create.call_args.kwargs['message'], 'Storm Signal 3 has ended.')
        self.assertEqual(create.call_args.kwargs['event_key'], 'evacuation:51:closed')

    def test_notification_save_failure_does_not_escape_or_undo_operation(self):
        with (
            patch.object(
                evacuation_routes,
                'create_resident_notifications',
                side_effect=RuntimeError('notification storage unavailable'),
            ),
            patch.object(evacuation_routes.db.session, 'rollback') as rollback,
            patch.object(evacuation_routes.db.session, 'commit'),
        ):
            evacuation_routes._send_resident_operation_notifications(
                [('evacuation_opened', self.operation, None)]
            )

        rollback.assert_called_once()

    def test_push_delivery_failure_does_not_rollback_saved_notification(self):
        notification = SimpleNamespace(
            id=88,
            resident_account_id=10,
            event_type='evacuation_opened',
            resource_type='evacuation_operation',
            title='Evacuation open',
            message='Storm Signal 3 is open.',
        )
        with (
            patch.object(
                evacuation_routes,
                'create_resident_notifications',
                return_value=[notification],
            ),
            patch.object(evacuation_routes.db.session, 'commit') as commit,
            patch.object(evacuation_routes.db.session, 'rollback') as rollback,
            patch.object(
                evacuation_routes,
                'send_resident_operation_push_notifications',
                side_effect=RuntimeError('push gateway unavailable'),
            ),
        ):
            evacuation_routes._send_resident_operation_notifications(
                [('evacuation_opened', self.operation, None)]
            )

        commit.assert_called_once()
        rollback.assert_not_called()

    def test_resident_push_is_sent_once_per_saved_device_to_the_map(self):
        active_residents_query = SimpleNamespace()
        active_residents_query.filter = lambda *args: active_residents_query
        active_residents_query.all = lambda: [(10,)]
        subscriptions_query = SimpleNamespace()
        subscriptions_query.filter = lambda *args: subscriptions_query
        subscriptions_query.all = lambda: [
            (31, 10, 'https://push.example/device-a', 'public-a', 'auth-a'),
            (32, 10, 'https://push.example/device-b', 'public-b', 'auth-b'),
        ]
        webpush = Mock()

        class FakeWebPushException(Exception):
            def __init__(self, status_code):
                self.response = SimpleNamespace(status_code=status_code)

        pywebpush = ModuleType('pywebpush')
        pywebpush.WebPushException = FakeWebPushException
        pywebpush.webpush = webpush
        notification = {
            'id': 88,
            'resident_account_id': 10,
            'event_type': 'evacuation_opened',
            'title': 'Evacuation open',
            'message': 'Storm Signal 3: evacuation is now open. Open EvacWay to find your center.',
        }
        self.app.config.update(
            VAPID_PUBLIC_KEY='test-public',
            VAPID_PRIVATE_KEY='test-private',
            VAPID_CLAIMS_SUB='mailto:test@example.com',
            FRONTEND_URL_PUBLIC='https://evacway.vercel.app',
        )

        with (
            self.app.app_context(),
            patch.object(
                notification_service.db.session,
                'query',
                side_effect=[active_residents_query, subscriptions_query],
            ),
            patch.object(notification_service.db.session, 'remove'),
            patch.dict(sys.modules, {'pywebpush': pywebpush}),
        ):
            notification_service._async_send_resident_operation_push_notifications(
                self.app, [notification]
            )

        self.assertEqual(webpush.call_count, 2)
        payload = json.loads(webpush.call_args_list[0].kwargs['data'])
        self.assertEqual(payload['title'], 'Evacuation open')
        self.assertEqual(payload['url'], 'https://evacway.vercel.app/map')
        self.assertEqual(payload['eventType'], 'evacuation_opened')

    def test_push_scheduler_accepts_only_the_three_evacuation_events(self):
        notifications = [
            {
                'id': 1,
                'resident_account_id': 10,
                'event_type': 'evacuation_opened',
                'resource_type': 'evacuation_operation',
                'title': 'Evacuation open',
                'message': 'A storm is open.',
            },
            {
                'id': 2,
                'resident_account_id': 10,
                'event_type': 'hazard_report_validated',
                'resource_type': 'hazard_report',
                'title': 'Hazard',
                'message': 'A hazard changed.',
            },
        ]
        with (
            self.app.app_context(),
            patch.object(notification_service._push_executor, 'submit') as submit,
        ):
            notification_service.send_resident_operation_push_notifications(notifications)

        submitted_data = submit.call_args.args[2]
        self.assertEqual(len(submitted_data), 1)
        self.assertEqual(submitted_data[0]['event_type'], 'evacuation_opened')

    def test_resident_without_saved_push_subscription_gets_no_push(self):
        active_residents_query = SimpleNamespace()
        active_residents_query.filter = lambda *args: active_residents_query
        active_residents_query.all = lambda: [(10,)]
        subscriptions_query = SimpleNamespace()
        subscriptions_query.filter = lambda *args: subscriptions_query
        subscriptions_query.all = lambda: []
        webpush = Mock()

        class FakeWebPushException(Exception):
            pass

        pywebpush = ModuleType('pywebpush')
        pywebpush.WebPushException = FakeWebPushException
        pywebpush.webpush = webpush
        notification = {
            'id': 89,
            'resident_account_id': 10,
            'event_type': 'evacuation_extended',
            'title': 'Evacuation extended',
            'message': 'Storm Signal 3: now open until December 02, 2026 at 10:00 AM.',
        }
        self.app.config.update(
            VAPID_PUBLIC_KEY='test-public',
            VAPID_PRIVATE_KEY='test-private',
            VAPID_CLAIMS_SUB='mailto:test@example.com',
        )

        with (
            self.app.app_context(),
            patch.object(
                notification_service.db.session,
                'query',
                side_effect=[active_residents_query, subscriptions_query],
            ),
            patch.object(notification_service.db.session, 'remove'),
            patch.dict(sys.modules, {'pywebpush': pywebpush}),
        ):
            notification_service._async_send_resident_operation_push_notifications(
                self.app, [notification]
            )

        webpush.assert_not_called()

    def test_expired_resident_push_subscription_is_removed(self):
        active_residents_query = SimpleNamespace()
        active_residents_query.filter = lambda *args: active_residents_query
        active_residents_query.all = lambda: [(10,)]
        subscriptions_query = SimpleNamespace()
        subscriptions_query.filter = lambda *args: subscriptions_query
        subscriptions_query.all = lambda: [
            (31, 10, 'https://push.example/device-a', 'public-a', 'auth-a'),
        ]
        expired_query = SimpleNamespace()
        expired_query.filter = lambda *args: expired_query
        expired_query.delete = Mock(return_value=1)

        class FakeWebPushException(Exception):
            def __init__(self, status_code):
                self.response = SimpleNamespace(status_code=status_code)

        pywebpush = ModuleType('pywebpush')
        pywebpush.WebPushException = FakeWebPushException
        pywebpush.webpush = Mock(
            side_effect=FakeWebPushException(410)
        )
        notification = {
            'id': 88,
            'resident_account_id': 10,
            'event_type': 'evacuation_closed',
            'title': 'Evacuation closed',
            'message': 'Storm Signal 3 has ended.',
        }
        self.app.config.update(
            VAPID_PUBLIC_KEY='test-public',
            VAPID_PRIVATE_KEY='test-private',
            VAPID_CLAIMS_SUB='mailto:test@example.com',
        )

        with (
            self.app.app_context(),
            patch.object(
                notification_service.db.session,
                'query',
                side_effect=[active_residents_query, subscriptions_query],
            ),
            patch.object(notification_service.db.session, 'remove'),
            patch.object(notification_service.db.session, 'commit') as commit,
            patch.object(notification_service.db.session, 'rollback') as rollback,
            patch.object(notification_service.PushSubscription, 'query') as query,
            patch.dict(sys.modules, {'pywebpush': pywebpush}),
        ):
            query.filter.return_value = expired_query
            notification_service._async_send_resident_operation_push_notifications(
                self.app, [notification]
            )

        expired_query.delete.assert_called_once_with(synchronize_session=False)
        commit.assert_called_once()
        rollback.assert_not_called()

    def test_resident_alert_records_are_scoped_to_resident_account(self):
        residents = [SimpleNamespace(id=10), SimpleNamespace(id=11)]
        existing_query = SimpleNamespace()
        existing_query.filter = lambda *args: existing_query
        existing_query.all = lambda: [(11,)]
        with (
            patch.object(ResidentAccount, 'query') as resident_query,
            patch.object(notification_service.db.session, 'query', return_value=existing_query),
            patch.object(notification_service.db.session, 'add_all') as add_all,
            patch.object(notification_service.db.session, 'flush'),
        ):
            resident_query.filter_by.return_value.all.return_value = residents
            rows = notification_service.create_resident_notifications(
                'evacuation_opened', 51, 'Evacuation open', 'Storm Signal 3 is open.',
                'evacuation:51:opened',
            )

        self.assertEqual(len(rows), 1)
        self.assertIsNone(rows[0].user_id)
        self.assertEqual(rows[0].resident_account_id, 10)
        self.assertEqual(rows[0].resource_type, 'evacuation_operation')
        add_all.assert_called_once_with(rows)

    def test_owner_is_selected_from_validated_jwt_account_type(self):
        with (
            patch.object(notification_routes, 'get_jwt', return_value={'account_type': 'resident_account'}),
            patch.object(notification_routes, '_current_user_id', return_value=21),
        ):
            self.assertEqual(notification_routes._current_owner(), ('resident_account_id', 21))

        with (
            patch.object(notification_routes, 'get_jwt', return_value={'account_type': 'user'}),
            patch.object(notification_routes, '_current_user_id', return_value=21),
        ):
            self.assertEqual(notification_routes._current_owner(), ('user_id', 21))


if __name__ == '__main__':
    unittest.main()
