import re

from flask import Blueprint, request, jsonify
from flask_jwt_extended import jwt_required, get_jwt_identity
from sqlalchemy import func
from sqlalchemy.orm import joinedload, selectinload

from models import (
    db,
    Barangay,
    Family,
    Resident,
    RosterYear,
    EvacuationAssignment,
    EvacuationCenterBuilding,
    EvacuationCenterRoom,
    EvacuationCenter,
    CenterBarangay,
    SystemLog,
    active_assignment_year_filter,
    get_active_roster_year_id,
)

from utils import role_required


barangays_bp = Blueprint('barangays', __name__)


def _clean_barangay_name(value):
    """Trim and collapse internal whitespace."""
    return re.sub(r'\s+', ' ', str(value or '').strip())


def _normalized_name_column():
    """SQL expression: lower(trim + collapsed whitespace) of Barangay.name."""
    return func.lower(
        func.regexp_replace(func.trim(Barangay.name), r'\s+', ' ', 'g')
    )


def _active_roster_year_id():
    row = (
        RosterYear.query.filter_by(is_active=True)
        .order_by(RosterYear.year.desc())
        .first()
    )
    return row.id if row else None


@barangays_bp.route('/api/barangays/public', methods=['GET'])
def get_public_barangays():
    # Barangays are hard-deleted when retired, so persisted rows are current.
    barangays = db.session.query(Barangay.id, Barangay.name).order_by(
        Barangay.name.asc()
    ).all()
    return jsonify([
        {"id": barangay_id, "name": barangay_name}
        for barangay_id, barangay_name in barangays
    ]), 200


# =========================================================
# GET ALL BARANGAYS
# Counts are computed with grouped queries in total,
# instead of N+1 queries per barangay.
# =========================================================
@barangays_bp.route('/api/barangays', methods=['GET'])
@jwt_required()
@role_required('admin', 'lgu_personnel')
def get_barangays():

    barangays = Barangay.query.order_by(
        Barangay.name.asc()
    ).all()

    active_year_id = _active_roster_year_id()

    fam_count_q = db.session.query(
        Family.barangay_id,
        func.count(func.distinct(Family.id))
    )
    if active_year_id is not None:
        fam_count_q = fam_count_q.filter(Family.roster_year_id == active_year_id)
    family_counts = dict(fam_count_q.group_by(Family.barangay_id).all())

    res_count_q = (
        db.session.query(
            Family.barangay_id,
            func.count(func.distinct(Resident.id))
        )
        .join(Resident, Resident.family_id == Family.id)
    )
    if active_year_id is not None:
        res_count_q = res_count_q.filter(Family.roster_year_id == active_year_id)
    resident_counts = dict(res_count_q.group_by(Family.barangay_id).all())

    center_counts = dict(
        db.session.query(
            CenterBarangay.barangay_id,
            func.count(func.distinct(EvacuationCenter.id))
        )
        .join(EvacuationCenter, EvacuationCenter.id == CenterBarangay.center_id)
        .filter(EvacuationCenter.is_active.is_(True))
        .group_by(CenterBarangay.barangay_id)
        .all()
    )

    assigned_q = (
        db.session.query(
            Family.barangay_id,
            func.count(func.distinct(Family.id))
        )
        .join(Resident, Resident.family_id == Family.id)
        .join(EvacuationAssignment, EvacuationAssignment.resident_id == Resident.id)
    )
    if active_year_id is not None:
        assigned_q = assigned_q.filter(Family.roster_year_id == active_year_id)
    assigned_family_counts = dict(assigned_q.group_by(Family.barangay_id).all())

    result = []

    for barangay in barangays:
        f_count = family_counts.get(barangay.id, 0)
        a_count = assigned_family_counts.get(barangay.id, 0)
        r_count = resident_counts.get(barangay.id, 0)
        result.append({
            "id": barangay.id,
            "name": barangay.name,
            "population": barangay.population,
            "household_count": f_count,
            "family_count": f_count,
            "assigned_family_count": a_count,
            "unassigned_family_count": max(f_count - a_count, 0),
            "resident_count": r_count,
            "evacuation_center_count": center_counts.get(barangay.id, 0)
        })

    return jsonify(result), 200


# =========================================================
# GET ONE BARANGAY
# Summary + families only (no members, no centers).
# Members load from /api/families/<id> and centers load from
# /api/barangays/<id>/evacuation-centers when they are needed.
# =========================================================
@barangays_bp.route(
    '/api/barangays/<int:barangay_id>',
    methods=['GET']
)
@jwt_required()
@role_required('admin', 'lgu_personnel')
def get_barangay(barangay_id):

    barangay = db.session.get(Barangay, barangay_id)

    if not barangay:
        return jsonify({
            "error": "Barangay not found"
        }), 404

    active_year_id = _active_roster_year_id()

    fam_q = Family.query.options(
        joinedload(Family.roster_year),
        joinedload(Family.barangay),
    ).filter(Family.barangay_id == barangay.id)
    if active_year_id is not None:
        fam_q = fam_q.filter(Family.roster_year_id == active_year_id)
    families = fam_q.order_by(Family.family_code.asc()).all()

    family_count = len(families)

    from routes.families import _family_list_rows
    family_rows = _family_list_rows(families)

    resident_count = sum(int(f.get("member_count") or 0) for f in family_rows)

    assigned_count = sum(
        1 for f in family_rows
        if (f.get("assigned_members") or 0) > 0 or f.get("current_room_id")
    )

    center_rows = _barangay_center_rows(barangay, False)
    evacuation_center_count = len(center_rows)
    buildings_map = {}
    for c_row in center_rows:
        for b_item in c_row.get("buildings", []):
            buildings_map[b_item["id"]] = b_item
    for f_row in family_rows:
        for a_item in f_row.get("assignments", []):
            b_id = a_item.get("building_id")
            if b_id and b_id not in buildings_map:
                buildings_map[b_id] = {
                    "id": b_id,
                    "name": a_item.get("building") or f"Building #{b_id}",
                    "center_id": a_item.get("center_id"),
                    "center_name": a_item.get("center"),
                }

    return jsonify({
        "id": barangay.id,
        "name": barangay.name,
        "population": barangay.population,
        "household_count": family_count,
        "family_count": family_count,
        "assigned_family_count": assigned_count,
        "unassigned_family_count": max(family_count - assigned_count, 0),
        "resident_count": resident_count,
        "evacuation_center_count": evacuation_center_count,
        "families": family_rows,
        "buildings": list(buildings_map.values()),
        "evacuation_centers": center_rows
    }), 200


# =========================================================
# GET EVACUATION CENTERS OF ONE BARANGAY
# Centers are linked through center_barangays; only rooms
# allocated to the requested barangay are included.
# =========================================================
def _barangay_center_rows(barangay, include_inactive):
    center_query = (
        EvacuationCenter.query
        .options(
            selectinload(EvacuationCenter.barangay_links).joinedload(CenterBarangay.barangay),
            selectinload(EvacuationCenter.amenities),
        )
        .join(CenterBarangay, CenterBarangay.center_id == EvacuationCenter.id)
        .filter(CenterBarangay.barangay_id == barangay.id)
    )
    if not include_inactive:
        center_query = center_query.filter(EvacuationCenter.is_active.is_(True))
    centers = center_query.order_by(EvacuationCenter.name.asc()).all()
    center_ids = [center.id for center in centers]
    center_by_id = {center.id: center for center in centers}
    barangay_color_by_center = {
        center.id: next(
            (link.color for link in center.barangay_links if link.barangay_id == barangay.id),
            None,
        )
        for center in centers
    }

    rooms = []
    buildings_by_center = {}
    if center_ids:
        room_query = EvacuationCenterRoom.query.options(
            selectinload(EvacuationCenterRoom.building),
        ).filter(
            EvacuationCenterRoom.evacuation_center_id.in_(center_ids)
        )
        if not include_inactive:
            room_query = room_query.filter(EvacuationCenterRoom.is_active.is_(True))
        rooms = room_query.order_by(EvacuationCenterRoom.room_number.asc()).all()

        center_buildings = EvacuationCenterBuilding.query.filter(
            EvacuationCenterBuilding.evacuation_center_id.in_(center_ids)
        ).order_by(EvacuationCenterBuilding.id.asc()).all()
        for bld in center_buildings:
            center_obj = center_by_id.get(bld.evacuation_center_id)
            buildings_by_center.setdefault(bld.evacuation_center_id, []).append({
                "id": bld.id,
                "name": bld.name or f"Building #{bld.id}",
                "status": bld.status or "open",
                "evacuation_center_id": bld.evacuation_center_id,
                "center_id": bld.evacuation_center_id,
                "center_name": center_obj.name if center_obj else None,
            })

    room_ids = [room.id for room in rooms]
    active_ry_id = get_active_roster_year_id()
    family_rows = []
    room_assigned_map = {}
    room_occupied_map = {}
    center_assigned_map = {}
    center_occupied_map = {}
    if center_ids:
        totals_q = (
            db.session.query(
                EvacuationAssignment.evacuation_center_id,
                func.count(EvacuationAssignment.id),
                func.count(EvacuationAssignment.checked_in_at)
            )
            .select_from(EvacuationAssignment)
            .outerjoin(Resident, Resident.id == EvacuationAssignment.resident_id)
            .outerjoin(Family, Family.id == Resident.family_id)
            .filter(
                EvacuationAssignment.evacuation_center_id.in_(center_ids)
            )
        )
        if active_ry_id is not None:
            totals_q = totals_q.filter(active_assignment_year_filter(active_ry_id))
        totals = totals_q.group_by(EvacuationAssignment.evacuation_center_id).all()
        for cid, c_ass, c_occ in totals:
            center_assigned_map[cid] = int(c_ass or 0)
            center_occupied_map[cid] = int(c_occ or 0)

    if room_ids:
        r_totals_q = (
            db.session.query(
                EvacuationAssignment.room_id,
                func.count(EvacuationAssignment.id),
                func.count(EvacuationAssignment.checked_in_at)
            )
            .select_from(EvacuationAssignment)
            .outerjoin(Resident, Resident.id == EvacuationAssignment.resident_id)
            .outerjoin(Family, Family.id == Resident.family_id)
            .filter(EvacuationAssignment.room_id.in_(room_ids))
        )
        if active_ry_id is not None:
            r_totals_q = r_totals_q.filter(active_assignment_year_filter(active_ry_id))
        r_totals = r_totals_q.group_by(EvacuationAssignment.room_id).all()
        for rid, r_ass, r_occ in r_totals:
            room_assigned_map[rid] = int(r_ass or 0)
            room_occupied_map[rid] = int(r_occ or 0)

        family_rows_q = (
            db.session.query(
                EvacuationAssignment.room_id,
                Resident.family_id,
                func.count(EvacuationAssignment.id),
                func.count(EvacuationAssignment.checked_in_at)
            )
            .join(Resident, Resident.id == EvacuationAssignment.resident_id)
            .join(Family, Family.id == Resident.family_id)
            .filter(
                EvacuationAssignment.room_id.in_(room_ids),
                Resident.family_id.isnot(None)
            )
        )
        if active_ry_id is not None:
            family_rows_q = family_rows_q.filter(active_assignment_year_filter(active_ry_id))
        family_rows = family_rows_q.group_by(EvacuationAssignment.room_id, Resident.family_id).all()

    family_ids = {family_id for _, family_id, _, _ in family_rows}
    families_by_id = {
        family.id: family
        for family in Family.query.filter(Family.id.in_(family_ids)).all()
    } if family_ids else {}
    families_by_room = {}

    for room_id, family_id, assigned_members, checked_in_members in family_rows:
        family = families_by_id.get(family_id)
        if family is None:
            continue
        c_in = int(checked_in_members or 0)
        families_by_room.setdefault(room_id, []).append({
            "id": family.id,
            "family_id": family.id,
            "barangay_id": family.barangay_id,
            "family_code": family.family_code,
            "head_name": family.head_name,
            "member_count": family.member_count,
            "contact_number": family.contact_number,
            "evacuation_status": "Assigned",
            "assigned_members": assigned_members,
            "checked_in_members": c_in,
            "is_checked_in": c_in > 0,
            "checkin_status": "Checked in" if c_in > 0 else "Not yet arrived"
        })

    for values in families_by_room.values():
        values.sort(key=lambda item: item["family_code"] or "")

    usage_by_room = EvacuationCenterRoom.bulk_capacity_usage(rooms) if rooms else {}
    rooms_by_center = {}
    for room in rooms:
        assigned = room_assigned_map.get(room.id, 0)
        occupied = room_occupied_map.get(room.id, 0)
        room_families = families_by_room.get(room.id, [])
        room_usage = usage_by_room.get(room.id) or room.capacity_usage()
        room_dict = room.to_dict(usage=room_usage)
        room_dict.update({
            "barangay_id": barangay.id,
            "barangay": {
                "id": barangay.id,
                "name": barangay.name,
                "color": barangay_color_by_center.get(room.evacuation_center_id),
            },
            "assigned_count": assigned,
            "assigned": assigned,
            "occupied": occupied,
            "capacity": room.people_spaces,
            "family_slots": room.family_slots,
            "people_spaces": room.people_spaces,
            **room_usage,
            "available": room_usage['available_spaces'],
            "unassigned": room_usage['available_spaces'],
            "is_fully_assigned": room_usage['is_full'],
            "families": room_families
        })
        rooms_by_center.setdefault(room.evacuation_center_id, []).append(room_dict)

    result = []
    for center in centers:
        center_links = sorted(
            center.barangay_links,
            key=lambda link: (
                link.barangay.name.casefold()
                if link.barangay and link.barangay.name
                else ""
            )
        )
        linked_barangays = [
            {"id": link.barangay.id, "name": link.barangay.name, "color": link.color}
            for link in center_links
            if link.barangay is not None
        ]
        center_rooms = rooms_by_center.get(center.id, [])
        assigned_in_barangay = sum(
            family["assigned_members"]
            for room in center_rooms
            for family in room["families"]
            if family.get("barangay_id") == barangay.id
        )
        assigned_families = {
            family["family_id"]
            for room in center_rooms
            for family in room["families"]
            if family.get("barangay_id") == barangay.id
        }
        total_room_capacity = sum(room["capacity"] or 0 for room in center_rooms)
        assigned_center = center_assigned_map.get(center.id, 0)
        occupied_center = center_occupied_map.get(center.id, 0)
        total_capacity = center.capacity
        effective_capacity = (
            total_capacity if total_capacity is not None else total_room_capacity
        )
        center_available = max(effective_capacity - occupied_center, 0)
        center_unassigned = max(effective_capacity - assigned_center, 0)
        result.append({
            "id": center.id,
            "name": center.name,
            "barangays": linked_barangays,
            "barangay": ", ".join(item["name"] for item in linked_barangays) or None,
            "shared_with": [
                linked for linked in linked_barangays if linked["id"] != barangay.id
            ],
            "capacity": total_capacity,
            "total_capacity": total_capacity,
            "occupied": occupied_center,
            "assigned": assigned_center,
            "total_assigned": assigned_center,
            "available": (
                max(total_capacity - occupied_center, 0)
                if total_capacity is not None
                else center_available
            ),
            "unassigned": (
                max(total_capacity - assigned_center, 0)
                if total_capacity is not None
                else center_unassigned
            ),
            "is_fully_assigned": bool(effective_capacity > 0 and assigned_center >= effective_capacity),
            "building_count": len(buildings_by_center.get(center.id, [])),
            "buildings": buildings_by_center.get(center.id, []),
            "room_count": len(center_rooms),
            "total_rooms": len(center_rooms),
            "barangay_room_count": len(center_rooms),
            "barangay_assigned": assigned_in_barangay,
            "barangay_assigned_families": len(assigned_families),
            "barangay_available": center_available,
            "center_type": center.center_type or "campus",
            "owner_name": center.owner_name,
            "building_material": center.building_material,
            "amenities": [a.name for a in center.amenities] if hasattr(center, 'amenities') and center.amenities else [],
            "hazard_exposure_score": center.hazard_exposure_score,
            "contact_number": center.contact_number,
            "is_active": center.is_active,
            "rooms": center_rooms
        })
    return result


@barangays_bp.route(
    '/api/barangays/<int:barangay_id>/evacuation-centers',
    methods=['GET']
)
@jwt_required()
@role_required('admin', 'lgu_personnel')
def get_barangay_evacuation_centers(barangay_id):

    barangay = db.session.get(Barangay, barangay_id)

    if not barangay:
        return jsonify({
            "error": "Barangay not found"
        }), 404

    include_inactive = request.args.get('include_inactive') == 'true'
    return jsonify(_barangay_center_rows(barangay, include_inactive)), 200


# =========================================================
# ADD BARANGAY
# =========================================================
@barangays_bp.route('/api/barangays', methods=['POST'])
@jwt_required()
@role_required('admin')
def add_barangay():

    data = request.get_json(silent=True)

    if not data:
        return jsonify({
            "error": "No data provided"
        }), 400

    name = data.get("name")

    if not name or not str(name).strip():
        return jsonify({
            "error": "Barangay name is required"
        }), 400

    name = _clean_barangay_name(name)

    existing = Barangay.query.filter(
        _normalized_name_column() == name.lower()
    ).first()

    if existing:
        return jsonify({
            "error": "Barangay already exists"
        }), 409

    raw_pop = data.get("population")
    population = 0
    if raw_pop is not None and str(raw_pop).strip() != "":
        try:
            population = int(raw_pop)
            if population < 0:
                return jsonify({"error": "Population cannot be negative"}), 400
        except (TypeError, ValueError):
            return jsonify({"error": "Population must be a valid integer"}), 400

    geom = data.get("geom") or None

    barangay = Barangay(
        name=name,
        population=population,
        geom=geom
    )

    db.session.add(barangay)
    db.session.add(SystemLog(
        user_id=get_jwt_identity(),
        action=f"Added barangay '{barangay.name}'"
    ))
    db.session.commit()

    return jsonify({
        "message": "Barangay added successfully",
        "id": barangay.id,
        "name": barangay.name,
        "barangay": {
            "id": barangay.id,
            "name": barangay.name,
            "population": barangay.population,
            "family_count": 0,
            "assigned_family_count": 0,
            "unassigned_family_count": 0,
            "resident_count": 0,
            "evacuation_center_count": 0
        }
    }), 201


# =========================================================
# UPDATE BARANGAY
# =========================================================
@barangays_bp.route('/api/barangays/<int:barangay_id>', methods=['PUT'])
@jwt_required()
@role_required('admin')
def update_barangay(barangay_id):
    barangay = db.session.get(Barangay, barangay_id)
    if not barangay:
        return jsonify({"error": "Barangay not found"}), 404

    data = request.get_json(silent=True) or {}

    if "name" in data:
        new_name = _clean_barangay_name(data.get("name"))
        if not new_name:
            return jsonify({"error": "Barangay name cannot be empty"}), 400
        duplicate = Barangay.query.filter(
            _normalized_name_column() == new_name.lower(),
            Barangay.id != barangay.id
        ).first()
        if duplicate:
            return jsonify({"error": f"Barangay '{new_name}' already exists"}), 409

        old_name = barangay.name
        barangay.name = new_name



    if "population" in data:
        raw_pop = data.get("population")
        if raw_pop is None or str(raw_pop).strip() == "":
            barangay.population = 0
        else:
            try:
                pop_val = int(raw_pop)
                if pop_val < 0:
                    return jsonify({"error": "Population cannot be negative"}), 400
                barangay.population = pop_val
            except (TypeError, ValueError):
                return jsonify({"error": "Population must be a valid integer"}), 400

    db.session.add(SystemLog(
        user_id=get_jwt_identity(),
        action=f"Updated barangay '{barangay.name}' (ID: {barangay.id})"
    ))
    db.session.commit()

    active_year_id = _active_roster_year_id()
    f_q = db.session.query(func.count(func.distinct(Family.id))).filter(Family.barangay_id == barangay.id)
    r_q = (
        db.session.query(func.count(func.distinct(Resident.id)))
        .join(Family, Resident.family_id == Family.id)
        .filter(Family.barangay_id == barangay.id)
    )
    if active_year_id is not None:
        f_q = f_q.filter(Family.roster_year_id == active_year_id)
        r_q = r_q.filter(Family.roster_year_id == active_year_id)
    f_count = f_q.scalar() or 0
    r_count = r_q.scalar() or 0
    c_count = CenterBarangay.query.join(
        EvacuationCenter,
        EvacuationCenter.id == CenterBarangay.center_id
    ).filter(
        CenterBarangay.barangay_id == barangay.id,
        EvacuationCenter.is_active.is_(True)
    ).count()

    return jsonify({
        "message": f"Barangay '{barangay.name}' updated successfully.",
        "id": barangay.id,
        "name": barangay.name,
        "barangay": {
            "id": barangay.id,
            "name": barangay.name,
            "population": barangay.population,
            "household_count": f_count,
            "family_count": f_count,
            "resident_count": r_count,
            "evacuation_center_count": c_count
        }
    }), 200


# =========================================================
# DELETE BARANGAY (SAFE CHECK)
# =========================================================
@barangays_bp.route('/api/barangays/<int:barangay_id>', methods=['DELETE'])
@jwt_required()
@role_required('admin')
def delete_barangay(barangay_id):
    barangay = db.session.get(Barangay, barangay_id)
    if not barangay:
        return jsonify({"error": "Barangay not found"}), 404

    family_count = Family.query.filter_by(barangay_id=barangay.id).count()
    if family_count > 0:
        return jsonify({
            "error": f"Cannot delete '{barangay.name}' because it has {family_count} registered household(s). Remove or transfer households first."
        }), 400

    center_count = CenterBarangay.query.filter_by(barangay_id=barangay.id).count()
    if center_count > 0:
        return jsonify({
            "error": f"Cannot delete '{barangay.name}' because it has {center_count} linked evacuation center(s)."
        }), 400

    name = barangay.name
    db.session.delete(barangay)
    db.session.add(SystemLog(
        user_id=get_jwt_identity(),
        action=f"Deleted barangay '{name}' (ID: {barangay_id})"
    ))
    db.session.commit()

    return jsonify({
        "message": f"Barangay '{name}' deleted successfully.",
        "id": barangay_id
    }), 200


# =========================================================
# GET FAMILIES OF ONE BARANGAY
# Family summaries only. Use /api/families/<id> for members.
# =========================================================
@barangays_bp.route(
    '/api/barangays/<int:barangay_id>/families',
    methods=['GET']
)
@jwt_required()
@role_required('admin', 'lgu_personnel')
def get_barangay_families(barangay_id):

    barangay = db.session.get(Barangay, barangay_id)

    if not barangay:
        return jsonify({
            "error": "Barangay not found"
        }), 404

    active_year_id = _active_roster_year_id()
    fam_q = Family.query.options(
        joinedload(Family.roster_year),
        joinedload(Family.barangay),
    ).filter(Family.barangay_id == barangay_id)
    if active_year_id is not None:
        fam_q = fam_q.filter(Family.roster_year_id == active_year_id)
    families = fam_q.order_by(Family.family_code.asc()).all()

    from routes.families import _family_list_rows
    return jsonify(_family_list_rows(families)), 200
