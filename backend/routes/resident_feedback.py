import csv
import io
from datetime import timedelta

from flask import Blueprint, Response, jsonify, request
from flask_jwt_extended import get_jwt, get_jwt_identity
from sqlalchemy import case, func

from models import (
    Barangay,
    EvacuationAssignment,
    EvacuationCenter,
    EvacuationCenterBuilding,
    EvacuationCenterRoom,
    Family,
    Resident,
    ResidentAccount,
    ResidentFeedback,
    StaffNotification,
    SystemLog,
    User,
    db,
    to_utc_iso,
    utc_now,
)
from services.notifications import (
    create_staff_notifications,
    send_staff_push_notifications,
)
from utils import role_required


def _safe_log_action(text):
    return str(text or '').strip()[:255]

resident_feedback_bp = Blueprint('resident_feedback', __name__)

VALID_FEEDBACK_CATEGORIES = (
    'need_request',
    'facility_condition',
    'safety_accessibility',
    'experience',
)
CATEGORY_LABELS = {
    'need_request': 'Need / Supply Request',
    'facility_condition': 'Facility Condition',
    'safety_accessibility': 'Safety / Accessibility',
    'experience': 'General Experience',
}
VALID_FEEDBACK_STATUSES = ('new', 'reviewed', 'addressed')
VALID_FEEDBACK_NEEDS = (
    'food',
    'water',
    'medicine',
    'blankets',
    'hygiene_kit',
    'power_lighting',
    'sanitation',
    'medical_attention',
)
NEED_LABELS = {
    'food': 'Food',
    'water': 'Water',
    'medicine': 'Medicine',
    'blankets': 'Blankets / Mats',
    'hygiene_kit': 'Hygiene Kit',
    'power_lighting': 'Power / Lighting',
    'sanitation': 'Sanitation / CR',
    'medical_attention': 'Medical Attention',
}
RATE_LIMIT_WINDOW_MINUTES = 10
RATE_LIMIT_MAX_SUBMISSIONS = 5


def _safe_csv_cell(value):
    text = '' if value is None else str(value)
    if text and text[0] in ('=', '+', '-', '@', '\t', '\r'):
        return "'" + text
    return text


def _resolve_resident_context(account):
    """Return resident record, full name, barangay, and assigned center/building/room."""
    resident = db.session.get(Resident, account.resident_id) if account.resident_id else None
    family = db.session.get(Family, resident.family_id) if resident and resident.family_id else None

    barangay_name = (
        db.session.query(Barangay.name).filter_by(id=family.barangay_id).scalar()
        if family and family.barangay_id
        else None
    )
    if not barangay_name and resident:
        barangay_name = resident.barangay

    center_id = None
    building_id = None
    room_id = None
    if resident:
        assignment = (
            EvacuationAssignment.query.filter_by(resident_id=resident.id)
            .order_by(EvacuationAssignment.id.asc())
            .first()
        )
        if assignment:
            room = (
                db.session.get(EvacuationCenterRoom, assignment.room_id)
                if assignment.room_id
                else None
            )
            if room:
                room_id = room.id
                building_id = room.building_id
                center_id = room.evacuation_center_id
            else:
                center_id = assignment.evacuation_center_id

    roster_name = resident.get_full_name() if resident else ''
    effective_name = (account.display_name or '').strip() or roster_name or account.email or 'Resident'

    return {
        'resident': resident,
        'resident_name': effective_name,
        'barangay_name': barangay_name,
        'center_id': center_id,
        'building_id': building_id,
        'room_id': room_id,
    }


def _serialize_feedback(item, lookup=None):
    lookup = lookup or {}
    accounts_map = lookup.get('accounts', {})
    residents_map = lookup.get('residents', {})
    centers_map = lookup.get('centers', {})
    buildings_map = lookup.get('buildings', {})
    rooms_map = lookup.get('rooms', {})
    users_map = lookup.get('users', {})

    account = accounts_map.get(item.resident_account_id)
    resident = residents_map.get(item.resident_id) if item.resident_id else None
    resident_name = (
        ((account.display_name or '').strip() if account else '')
        or (resident.get_full_name() if resident else '')
        or (account.email if account else '')
        or 'Resident'
    )
    contact_number = (
        ((account.contact_number or '').strip() if account else '')
        or ((resident.contact_number or '').strip() if resident else '')
        or None
    )
    center_name = centers_map.get(item.evacuation_center_id) if item.evacuation_center_id else None
    building_name = buildings_map.get(item.building_id) if item.building_id else None
    room_number = rooms_map.get(item.room_id) if item.room_id else None
    handled_by_name = users_map.get(item.handled_by_user_id) if item.handled_by_user_id else None

    needs_list = item.needs if isinstance(item.needs, list) else []

    return {
        'id': item.id,
        'resident_account_id': item.resident_account_id,
        'resident_id': item.resident_id,
        'resident_name': resident_name,
        'contact_number': contact_number,
        'barangay_name': item.barangay_name,
        'evacuation_center_id': item.evacuation_center_id,
        'center_name': center_name,
        'building_id': item.building_id,
        'building_name': building_name,
        'room_id': item.room_id,
        'room_number': room_number,
        'category': item.category,
        'category_label': CATEGORY_LABELS.get(item.category, item.category),
        'needs': needs_list,
        'rating': item.rating,
        'message': item.message,
        'status': item.status,
        'staff_response': item.staff_response,
        'handled_by_user_id': item.handled_by_user_id,
        'handled_by_name': handled_by_name,
        'handled_at': to_utc_iso(item.handled_at),
        'created_at': to_utc_iso(item.created_at),
        'updated_at': to_utc_iso(item.updated_at),
    }


def _build_lookup_maps(items):
    if not items:
        return {}
    account_ids = {i.resident_account_id for i in items if i.resident_account_id}
    resident_ids = {i.resident_id for i in items if i.resident_id}
    center_ids = {i.evacuation_center_id for i in items if i.evacuation_center_id}
    building_ids = {i.building_id for i in items if i.building_id}
    room_ids = {i.room_id for i in items if i.room_id}
    user_ids = {i.handled_by_user_id for i in items if i.handled_by_user_id}

    accounts = (
        {a.id: a for a in ResidentAccount.query.filter(ResidentAccount.id.in_(account_ids)).all()}
        if account_ids else {}
    )
    residents = (
        {r.id: r for r in Resident.query.filter(Resident.id.in_(resident_ids)).all()}
        if resident_ids else {}
    )
    centers = (
        dict(
            db.session.query(EvacuationCenter.id, EvacuationCenter.name)
            .filter(EvacuationCenter.id.in_(center_ids))
            .all()
        )
        if center_ids else {}
    )
    buildings = (
        dict(
            db.session.query(EvacuationCenterBuilding.id, EvacuationCenterBuilding.name)
            .filter(EvacuationCenterBuilding.id.in_(building_ids))
            .all()
        )
        if building_ids else {}
    )
    rooms = (
        dict(
            db.session.query(EvacuationCenterRoom.id, EvacuationCenterRoom.room_number)
            .filter(EvacuationCenterRoom.id.in_(room_ids))
            .all()
        )
        if room_ids else {}
    )
    users = (
        dict(
            db.session.query(User.id, User.name)
            .filter(User.id.in_(user_ids))
            .all()
        )
        if user_ids else {}
    )
    return {
        'accounts': accounts,
        'residents': residents,
        'centers': centers,
        'buildings': buildings,
        'rooms': rooms,
        'users': users,
    }


def _parse_optional_int(value, field_name):
    if value is None or value == '':
        return None, None
    try:
        parsed = int(value)
        if parsed <= 0:
            raise ValueError
        return parsed, None
    except (TypeError, ValueError):
        return None, f'Invalid {field_name}.'


@resident_feedback_bp.route('/api/resident-feedback', methods=['POST'])
@role_required('resident')
def submit_resident_feedback():
    if get_jwt().get('account_type') != 'resident_account':
        return jsonify({'error': 'Resident account required.'}), 403

    account_id = int(get_jwt_identity())
    account = db.session.get(ResidentAccount, account_id)
    if not account or not account.is_active:
        return jsonify({'error': 'Resident account is inactive or not found.'}), 403

    data = request.get_json(silent=True) or {}

    category = str(data.get('category') or 'need_request').strip().lower()
    if category not in VALID_FEEDBACK_CATEGORIES:
        return jsonify({
            'error': f"Invalid category. Choose one of: {', '.join(VALID_FEEDBACK_CATEGORIES)}."
        }), 400

    raw_needs = data.get('needs')
    if raw_needs is None:
        needs = []
    elif isinstance(raw_needs, list):
        needs = []
        seen = set()
        for entry in raw_needs:
            key = str(entry or '').strip().lower()
            if key not in VALID_FEEDBACK_NEEDS:
                return jsonify({'error': f"Invalid need option: '{entry}'."}), 400
            if key not in seen:
                seen.add(key)
                needs.append(key)
    else:
        return jsonify({'error': 'Needs must be a list.'}), 400

    raw_rating = data.get('rating')
    rating = None
    if raw_rating is not None and raw_rating != '':
        try:
            rating = int(raw_rating)
        except (TypeError, ValueError):
            return jsonify({'error': 'Rating must be an integer between 1 and 5.'}), 400
        if rating < 1 or rating > 5:
            return jsonify({'error': 'Rating must be between 1 and 5.'}), 400

    message = str(data.get('message') or '').strip()
    if len(message) < 5:
        return jsonify({'error': 'Please enter a message of at least 5 characters.'}), 400
    if len(message) > 1500:
        return jsonify({'error': 'Message must be 1,500 characters or fewer.'}), 400

    # Rate-limit burst spam per resident account
    cutoff = utc_now() - timedelta(minutes=RATE_LIMIT_WINDOW_MINUTES)
    recent_count = (
        ResidentFeedback.query.filter(
            ResidentFeedback.resident_account_id == account.id,
            ResidentFeedback.created_at >= cutoff,
        ).count()
    )
    if recent_count >= RATE_LIMIT_MAX_SUBMISSIONS:
        return jsonify({
            'error': 'You have sent several feedback messages recently. Please wait a few minutes before sending another.'
        }), 429

    ctx = _resolve_resident_context(account)
    center_id = ctx['center_id']
    building_id = ctx['building_id']
    room_id = ctx['room_id']

    if 'evacuation_center_id' in data:
        parsed_center_id, err = _parse_optional_int(data.get('evacuation_center_id'), 'evacuation center')
        if err:
            return jsonify({'error': err}), 400
        if parsed_center_id is None:
            center_id = None
            building_id = None
            room_id = None
        else:
            center = db.session.query(EvacuationCenter.id, EvacuationCenter.name).filter_by(id=parsed_center_id).first()
            if not center:
                return jsonify({'error': 'Selected evacuation center was not found.'}), 404
            center_id = parsed_center_id
            if parsed_center_id != ctx['center_id']:
                building_id = None
                room_id = None

    if 'building_id' in data:
        parsed_building_id, err = _parse_optional_int(data.get('building_id'), 'building')
        if err:
            return jsonify({'error': err}), 400
        if parsed_building_id is None:
            building_id = None
        else:
            if center_id is None:
                return jsonify({'error': 'Select an evacuation center before selecting a building.'}), 400
            building = db.session.query(
                EvacuationCenterBuilding.id,
                EvacuationCenterBuilding.evacuation_center_id,
            ).filter_by(id=parsed_building_id).first()
            if not building:
                return jsonify({'error': 'Selected building was not found.'}), 404
            if building.evacuation_center_id != center_id:
                return jsonify({'error': 'Selected building does not belong to the chosen evacuation center.'}), 400
            building_id = parsed_building_id
            if building_id != ctx['building_id']:
                room_id = None

    feedback = ResidentFeedback(
        resident_account_id=account.id,
        resident_id=ctx['resident'].id if ctx['resident'] else None,
        evacuation_center_id=center_id,
        building_id=building_id,
        room_id=room_id,
        barangay_name=ctx['barangay_name'],
        category=category,
        needs=needs,
        rating=rating,
        message=message,
        status='new',
    )
    db.session.add(feedback)
    db.session.flush()

    lookup = _build_lookup_maps([feedback])
    serialized = _serialize_feedback(feedback, lookup)

    location_parts = [p for p in (serialized['center_name'], serialized['building_name'], serialized['room_number']) if p]
    location_suffix = f" ({' · '.join(location_parts)})" if location_parts else ''
    category_label = CATEGORY_LABELS.get(category, 'Feedback')
    preview = message if len(message) <= 120 else message[:117] + '...'
    notif_title = f"Resident Feedback: {category_label}"[:120]
    notif_message = f"{serialized['resident_name']}{location_suffix}: {preview}"[:240]

    staff_notifications = create_staff_notifications(
        event_type='feedback_submitted',
        resource_type='resident_feedback',
        resource_id=feedback.id,
        title=notif_title,
        message=notif_message,
        is_emergency=False,
    )
    db.session.add(
        SystemLog(
            user_id=None,
            action=_safe_log_action(
                f"Resident feedback #{feedback.id} submitted by {serialized['resident_name']} ({category_label})"
            ),
        )
    )
    db.session.commit()

    try:
        send_staff_push_notifications(staff_notifications)
    except Exception:
        pass

    return jsonify(serialized), 201


@resident_feedback_bp.route('/api/resident-feedback/mine', methods=['GET'])
@role_required('resident')
def list_my_resident_feedback():
    if get_jwt().get('account_type') != 'resident_account':
        return jsonify({'error': 'Resident account required.'}), 403

    account_id = int(get_jwt_identity())
    items = (
        ResidentFeedback.query.filter_by(resident_account_id=account_id)
        .order_by(ResidentFeedback.created_at.desc(), ResidentFeedback.id.desc())
        .limit(100)
        .all()
    )
    lookup = _build_lookup_maps(items)
    return jsonify({
        'feedback': [_serialize_feedback(item, lookup) for item in items],
        'count': len(items),
    })


def _query_filtered_feedback():
    status_filter = (request.args.get('status') or '').strip().lower()
    category_filter = (request.args.get('category') or '').strip().lower()
    center_filter_raw = (request.args.get('center_id') or '').strip()
    search_query = (request.args.get('search') or '').strip().lower()

    query = ResidentFeedback.query
    if status_filter in VALID_FEEDBACK_STATUSES:
        query = query.filter(ResidentFeedback.status == status_filter)
    if category_filter in VALID_FEEDBACK_CATEGORIES:
        query = query.filter(ResidentFeedback.category == category_filter)
    if center_filter_raw:
        if center_filter_raw == 'general':
            query = query.filter(ResidentFeedback.evacuation_center_id.is_(None))
        else:
            try:
                query = query.filter(ResidentFeedback.evacuation_center_id == int(center_filter_raw))
            except ValueError:
                pass

    status_rank = case(
        (ResidentFeedback.status == 'new', 0),
        (ResidentFeedback.status == 'reviewed', 1),
        (ResidentFeedback.status == 'addressed', 2),
        else_=3,
    )
    items = (
        query.order_by(
            status_rank.asc(),
            ResidentFeedback.created_at.desc(),
            ResidentFeedback.id.desc(),
        )
        .limit(500)
        .all()
    )
    lookup = _build_lookup_maps(items)
    serialized = [_serialize_feedback(item, lookup) for item in items]

    if search_query:
        def _matches(entry):
            haystack = ' '.join(
                filter(
                    None,
                    [
                        str(entry.get('id', '')),
                        entry.get('resident_name') or '',
                        entry.get('barangay_name') or '',
                        entry.get('center_name') or '',
                        entry.get('building_name') or '',
                        entry.get('room_number') or '',
                        entry.get('category_label') or '',
                        entry.get('message') or '',
                        entry.get('staff_response') or '',
                        ' '.join(NEED_LABELS.get(n, n) for n in (entry.get('needs') or [])),
                    ],
                )
            ).lower()
            return search_query in haystack

        serialized = [entry for entry in serialized if _matches(entry)]

    return serialized


@resident_feedback_bp.route('/api/resident-feedback', methods=['GET'])
@role_required('admin', 'lgu_personnel')
def list_resident_feedback():
    serialized = _query_filtered_feedback()

    status_rows = (
        db.session.query(ResidentFeedback.status, func.count(ResidentFeedback.id))
        .group_by(ResidentFeedback.status)
        .all()
    )
    status_counts = {status: count for status, count in status_rows}
    new_count = int(status_counts.get('new', 0))
    reviewed_count = int(status_counts.get('reviewed', 0))
    addressed_count = int(status_counts.get('addressed', 0))
    total_count = new_count + reviewed_count + addressed_count

    open_needs_count = (
        ResidentFeedback.query.filter(
            ResidentFeedback.category == 'need_request',
            ResidentFeedback.status != 'addressed',
        ).count()
    )

    return jsonify({
        'feedback': serialized,
        'counts': {
            'total': total_count,
            'new': new_count,
            'reviewed': reviewed_count,
            'addressed': addressed_count,
            'open_needs': int(open_needs_count),
        },
    })


@resident_feedback_bp.route('/api/resident-feedback/<int:feedback_id>', methods=['PATCH'])
@role_required('admin', 'lgu_personnel')
def update_resident_feedback(feedback_id):
    feedback = db.session.get(ResidentFeedback, feedback_id)
    if not feedback:
        return jsonify({'error': 'Feedback entry not found.'}), 404

    data = request.get_json(silent=True) or {}
    previous_status = feedback.status
    previous_response = (feedback.staff_response or '').strip()

    if 'status' in data:
        next_status = str(data.get('status') or '').strip().lower()
        if next_status not in VALID_FEEDBACK_STATUSES:
            return jsonify({
                'error': f"Invalid status. Choose one of: {', '.join(VALID_FEEDBACK_STATUSES)}."
            }), 400
        feedback.status = next_status

    if 'staff_response' in data:
        raw_response = data.get('staff_response')
        cleaned = '' if raw_response is None else str(raw_response).strip()
        if len(cleaned) > 1500:
            return jsonify({'error': 'Staff response must be 1,500 characters or fewer.'}), 400
        feedback.staff_response = cleaned or None

    staff_user_id = int(get_jwt_identity())
    now = utc_now()
    feedback.handled_by_user_id = staff_user_id
    feedback.handled_at = now
    feedback.updated_at = now

    changed_status = feedback.status != previous_status
    changed_response = (feedback.staff_response or '').strip() != previous_response

    if (changed_status or changed_response) and feedback.resident_account_id:
        status_label = feedback.status.capitalize()
        title = (
            'Staff replied to your feedback'
            if changed_response and feedback.staff_response
            else f'Feedback marked {status_label}'
        )
        body = (
            feedback.staff_response[:220]
            if feedback.staff_response
            else f"Your {CATEGORY_LABELS.get(feedback.category, 'feedback').lower()} status is now {status_label}."
        )
        # Replace any older unread notification for the same feedback item so the resident bell stays tidy
        StaffNotification.query.filter_by(
            resident_account_id=feedback.resident_account_id,
            resource_type='resident_feedback',
            resource_id=feedback.id,
        ).delete(synchronize_session=False)
        db.session.add(
            StaffNotification(
                resident_account_id=feedback.resident_account_id,
                event_type='feedback_updated',
                resource_type='resident_feedback',
                resource_id=feedback.id,
                event_key=f"feedback:{feedback.id}:{now.strftime('%Y%m%d%H%M%S%f')}",
                title=title[:120],
                message=body[:240],
                is_emergency=False,
            )
        )

    db.session.add(
        SystemLog(
            user_id=staff_user_id,
            action=_safe_log_action(
                f"Updated resident feedback #{feedback.id} to status '{feedback.status}'"
            ),
        )
    )
    db.session.commit()

    lookup = _build_lookup_maps([feedback])
    return jsonify(_serialize_feedback(feedback, lookup))


@resident_feedback_bp.route('/api/resident-feedback/export', methods=['GET'])
@role_required('admin', 'lgu_personnel')
def export_resident_feedback():
    rows = _query_filtered_feedback()

    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow([
        'ID',
        'Submitted At (UTC)',
        'Resident Name',
        'Contact Number',
        'Barangay',
        'Evacuation Center',
        'Building',
        'Room',
        'Category',
        'Needs',
        'Rating',
        'Message',
        'Status',
        'Staff Response',
        'Handled By',
        'Handled At (UTC)',
    ])

    for item in rows:
        needs_text = ', '.join(NEED_LABELS.get(n, n) for n in (item.get('needs') or []))
        writer.writerow([
            _safe_csv_cell(item.get('id')),
            _safe_csv_cell(item.get('created_at')),
            _safe_csv_cell(item.get('resident_name')),
            _safe_csv_cell(item.get('contact_number') or ''),
            _safe_csv_cell(item.get('barangay_name') or ''),
            _safe_csv_cell(item.get('center_name') or 'General'),
            _safe_csv_cell(item.get('building_name') or ''),
            _safe_csv_cell(item.get('room_number') or ''),
            _safe_csv_cell(item.get('category_label') or ''),
            _safe_csv_cell(needs_text),
            _safe_csv_cell(item.get('rating') if item.get('rating') is not None else ''),
            _safe_csv_cell(item.get('message') or ''),
            _safe_csv_cell(item.get('status') or ''),
            _safe_csv_cell(item.get('staff_response') or ''),
            _safe_csv_cell(item.get('handled_by_name') or ''),
            _safe_csv_cell(item.get('handled_at') or ''),
        ])

    return Response(
        output.getvalue(),
        mimetype='text/csv; charset=utf-8',
        headers={
            'Content-Disposition': 'attachment; filename="evacway-resident-feedback.csv"',
            'Cache-Control': 'no-store',
        },
    )
