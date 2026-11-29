import csv
import io
import json
import os
import re
import tempfile
import uuid
import time
from datetime import date, datetime
from zoneinfo import ZoneInfo
from collections import defaultdict

from flask import Blueprint, request, jsonify, Response
from flask_jwt_extended import jwt_required
from openpyxl import Workbook
from openpyxl import load_workbook
from sqlalchemy import false, func, or_
from sqlalchemy.orm import selectinload, joinedload
from sqlalchemy.exc import IntegrityError
from flask_jwt_extended import get_jwt_identity

WHITESPACE_RE = re.compile(r'\s+')

from models import (
    db,
    Barangay,
    Family,
    Resident,
    ResidentAccount,
    EvacuationAssignment,
    EvacuationCenterBuilding,
    EvacuationCenterRoom,
    EvacuationCenter,
    CenterType,
    BuildingMaterial,
    SystemLog,
    RosterYear,
    active_assignment_year_filter,
    get_active_roster_year_id,
    philippines_now,
    to_utc_iso,
)

from utils import role_required


# ---------------------------------------------------------
# STAGING STORE FOR VALIDATED-BUT-UNCOMMITTED IMPORTS
# ---------------------------------------------------------
# token -> {file_bytes, preview, filename, barangay_id, expires_at, created_by}
# Also mirrored to a temp directory so multi-worker deployments (e.g. Gunicorn)
# and worker restarts can commit a token staged by another worker.
STAGED_IMPORTS = {}
STAGING_TTL_SECONDS = 900          # 15 minutes
MAX_FILE_SIZE = 10 * 1024 * 1024   # 10 MB
MAX_STAGED_PER_USER = 3
STAGING_DIR = os.path.join(tempfile.gettempdir(), 'evacway_staged_imports')
_STAGING_TOKEN_RE = re.compile(r'^[a-f0-9-]{36}$')

# Excel files (OOXML) are ZIP archives and start with 'PK' magic bytes.
# We check content by magic bytes, not just the file extension.
EXCEL_MAGIC = b'PK\x03\x04'


def _staged_file_paths(token):
    if not token or not isinstance(token, str) or not _STAGING_TOKEN_RE.match(token):
        return None, None
    return (
        os.path.join(STAGING_DIR, f'{token}.json'),
        os.path.join(STAGING_DIR, f'{token}.xlsx'),
    )


def _save_staged_import(token, entry):
    """Store staged upload in memory and mirror to disk for multi-worker safety."""
    STAGED_IMPORTS[token] = entry
    meta_path, xlsx_path = _staged_file_paths(token)
    if not meta_path or not xlsx_path:
        return
    try:
        os.makedirs(STAGING_DIR, exist_ok=True)
        with open(xlsx_path, 'wb') as f_xlsx:
            f_xlsx.write(entry['file_bytes'])
        meta = {
            'filename': entry.get('filename', 'import.xlsx'),
            'barangay_id': entry.get('barangay_id'),
            'expires_at': entry.get('expires_at'),
            'created_by': str(entry.get('created_by', '')),
        }
        with open(meta_path, 'w', encoding='utf-8') as f_meta:
            json.dump(meta, f_meta)
    except OSError:
        # In-memory entry remains usable if temp storage is unavailable.
        pass


def _get_staged_import(token):
    """Retrieve a staged upload from memory, falling back to disk across workers."""
    if not token or not isinstance(token, str):
        return None
    entry = STAGED_IMPORTS.get(token)
    if entry is not None:
        return entry
    meta_path, xlsx_path = _staged_file_paths(token)
    if not meta_path or not xlsx_path:
        return None
    if not (os.path.isfile(meta_path) and os.path.isfile(xlsx_path)):
        return None
    try:
        with open(meta_path, 'r', encoding='utf-8') as f_meta:
            meta = json.load(f_meta)
        with open(xlsx_path, 'rb') as f_xlsx:
            file_bytes = f_xlsx.read()
        entry = {
            'file_bytes': file_bytes,
            'filename': meta.get('filename', 'import.xlsx'),
            'barangay_id': meta.get('barangay_id'),
            'expires_at': float(meta.get('expires_at', 0)),
            'created_by': str(meta.get('created_by', '')),
        }
        STAGED_IMPORTS[token] = entry
        return entry
    except (OSError, ValueError, TypeError):
        return None


def _delete_staged_import(token):
    """Remove a staged upload from both memory and disk."""
    STAGED_IMPORTS.pop(token, None)
    meta_path, xlsx_path = _staged_file_paths(token)
    for path in (meta_path, xlsx_path):
        if path:
            try:
                if os.path.exists(path):
                    os.remove(path)
            except OSError:
                pass


def _cleanup_staged_imports():
    """Remove expired entries from memory and the temp staging directory."""
    now = time.time()
    for token in list(STAGED_IMPORTS.keys()):
        if STAGED_IMPORTS[token]['expires_at'] < now:
            _delete_staged_import(token)
    try:
        if os.path.isdir(STAGING_DIR):
            for fname in os.listdir(STAGING_DIR):
                if not fname.endswith('.json'):
                    continue
                token = fname[:-5]
                meta_path, _ = _staged_file_paths(token)
                if not meta_path:
                    continue
                try:
                    with open(meta_path, 'r', encoding='utf-8') as f_meta:
                        meta = json.load(f_meta)
                    if float(meta.get('expires_at', 0)) < now:
                        _delete_staged_import(token)
                except (OSError, ValueError, TypeError):
                    _delete_staged_import(token)
    except OSError:
        pass


class _BytesFileWrapper:
    """Minimal file-like wrapper so _preview_family_workbook can read from raw bytes."""
    def __init__(self, data, name):
        self._data = data
        self.filename = name

    def read(self):
        return self._data


families_bp = Blueprint('families', __name__)

FAMILY_EXPORT_FIELDS = [
    'family_code', 'head_name', 'member_count', 'barangay',
    'contact_number', 'address', 'evacuation_center', 'center_type',
    'buildings', 'rooms', 'assigned_members', 'evacuation_status',
]


def get_or_create_active_year():
    """
    Get or create the roster year corresponding to current calendar year in Asia/Manila.
    Ensures that this row has is_active=True and all other rows False in one transaction.
    Handles unique constraint race conditions where two requests create the same year at once.
    """
    current_year = datetime.now(ZoneInfo("Asia/Manila")).year
    try:
        year_row = RosterYear.query.filter_by(year=current_year).first()
        if not year_row:
            year_row = RosterYear(year=current_year, is_active=True)
            db.session.add(year_row)
            db.session.flush()

        year_row.is_active = True
        RosterYear.query.filter(RosterYear.id != year_row.id).update(
            {'is_active': False},
            synchronize_session=False
        )
        db.session.commit()
        return year_row
    except IntegrityError:
        db.session.rollback()
        year_row = RosterYear.query.filter_by(year=current_year).first()
        if year_row:
            if not year_row.is_active or RosterYear.query.filter(RosterYear.id != year_row.id, RosterYear.is_active == True).first():
                year_row.is_active = True
                RosterYear.query.filter(RosterYear.id != year_row.id).update(
                    {'is_active': False},
                    synchronize_session=False
                )
                db.session.commit()
            return year_row
        return RosterYear.query.filter_by(is_active=True).first()
    except Exception:
        db.session.rollback()
        return RosterYear.query.filter_by(year=current_year).first() or RosterYear.query.filter_by(is_active=True).first()


def get_active_roster_year_id():
    """Return the active RosterYear id without mutating state (or None if unseeded)."""
    row = (
        RosterYear.query.filter_by(is_active=True)
        .order_by(RosterYear.year.desc())
        .first()
    )
    return row.id if row else None


def _normalize_text(value):
    return re.sub(r'\s+', ' ', str(value or '').strip()).casefold()


def _resolve_barangay_by_id(raw_barangay_id):
    if raw_barangay_id is None or str(raw_barangay_id).strip() == '':
        return None
    try:
        parsed_id = int(str(raw_barangay_id).strip())
    except (TypeError, ValueError):
        return None
    return db.session.get(Barangay, parsed_id)


def _strip_barangay_prefix(norm_name):
    return re.sub(r'^(?:barangay|brgy\.?)\s+', '', norm_name).strip()


def _barangay_names_match(raw_name, target_name, all_barangays=None):
    norm_cell = _normalize_text(raw_name)
    norm_target = _normalize_text(target_name)
    if not norm_cell or not norm_target:
        return False
    if norm_cell == norm_target:
        return True
    if all_barangays:
        exact_other = any(
            _normalize_text(b.name) == norm_cell and _normalize_text(b.name) != norm_target
            for b in all_barangays
        )
        if exact_other:
            return False
    return _strip_barangay_prefix(norm_cell) == _strip_barangay_prefix(norm_target)


def _slugify_filename_part(value):
    slug = re.sub(r'[^a-z0-9]+', '-', str(value or '').strip().lower()).strip('-')
    return slug or 'barangay'


def _sync_barangay_population(barangay_id):
    """
    Deprecated / No-op: Do NOT overwrite the official census population (Barangay.population)
    with the count of registered roster residents. Registered residents count is computed
    live from Resident and Family queries without mutating the admin-entered census population.
    """
    return


def _build_head_resident_from_name(family_id, head_name):
    """Build a Household Head Resident record from a household's head_name string."""
    parts = re.sub(r'\s+', ' ', str(head_name or '').strip()).split(' ')
    first_name = (parts[0] if parts and parts[0] else 'Head')[:100]
    middle_name = (' '.join(parts[1:-1])[:100] if len(parts) > 2 else None)
    last_name = (parts[-1][:100] if len(parts) > 1 else '')
    return Resident(
        family_id=family_id,
        first_name=first_name,
        middle_name=middle_name,
        last_name=last_name,
        is_head_of_family=True,
        relationship_to_head='Household Head',
    )


def _sync_household_and_barangay(family, old_barangay_id=None):
    if not family:
        return []
    residents = (
        Resident.query.filter_by(family_id=family.id)
        .order_by(Resident.is_head_of_family.desc(), Resident.id.asc())
        .all()
    )
    barangay_name = family.barangay.name if family.barangay else ''

    if not residents and family.head_name:
        head_res = _build_head_resident_from_name(family.id, family.head_name)
        db.session.add(head_res)
        db.session.flush()
        residents = [head_res]

    if residents:
        heads = [r for r in residents if r.is_head_of_family]
        if len(heads) == 0:
            norm_head = _normalize_text(family.head_name)
            matched = next(
                (r for r in residents if _normalize_text(r.get_full_name()) == norm_head),
                None,
            )
            if not matched and norm_head:
                matched = next(
                    (
                        r for r in residents
                        if _normalize_text(f"{r.first_name} {r.last_name}") == norm_head
                    ),
                    None,
                )
            chosen = matched or residents[0]
            chosen.is_head_of_family = True
            if not chosen.relationship_to_head:
                chosen.relationship_to_head = 'Household Head'
            heads = [chosen]
        elif len(heads) > 1:
            norm_head = _normalize_text(family.head_name)
            primary = next(
                (r for r in heads if _normalize_text(r.get_full_name()) == norm_head),
                heads[0],
            )
            for r in heads:
                if r.id != primary.id:
                    r.is_head_of_family = False
                    if _normalize_text(r.relationship_to_head) in {'self', 'household head', ''}:
                        r.relationship_to_head = 'Family Member'
            heads = [primary]

        head_resident = heads[0]
        if _normalize_text(head_resident.relationship_to_head) in {'', 'self'}:
            head_resident.relationship_to_head = 'Household Head'
        computed_head_name = head_resident.get_full_name()
        if computed_head_name:
            family.head_name = computed_head_name

        count = len(residents)
        family.member_count = count
    else:
        family.member_count = 0

    _sync_barangay_population(family.barangay_id)
    if old_barangay_id and int(old_barangay_id) != int(family.barangay_id or 0):
        _sync_barangay_population(old_barangay_id)

    return residents


def _family_query(search='', barangay_id='', assignment_status='', building_id='', roster_year_id='', year=''):
    query = Family.query.join(Barangay, Family.barangay_id == Barangay.id)
    search = str(search or '').strip()

    if search:
        pattern = f'%{search}%'
        query = query.filter(or_(
            Family.family_code.ilike(pattern),
            Family.head_name.ilike(pattern),
            Family.contact_number.ilike(pattern),
            Family.address.ilike(pattern),
            Barangay.name.ilike(pattern),
            Family.id.in_(
                db.session.query(Resident.family_id).filter(
                    Resident.family_id.is_not(None),
                    or_(
                        Resident.first_name.ilike(pattern),
                        Resident.middle_name.ilike(pattern),
                        Resident.last_name.ilike(pattern),
                        func.concat_ws(
                            ' ',
                            Resident.first_name,
                            Resident.middle_name,
                            Resident.last_name,
                            Resident.suffix,
                        ).ilike(pattern),
                        func.concat_ws(
                            ' ',
                            Resident.first_name,
                            Resident.last_name,
                        ).ilike(pattern),
                    ),
                )
            ),
        ))

    if barangay_id:
        try:
            query = query.filter(Family.barangay_id == int(barangay_id))
        except (TypeError, ValueError):
            query = query.filter(false())

    if assignment_status == 'assigned':
        query = query.filter(Family.id.in_(
            db.session.query(Resident.family_id)
            .join(EvacuationAssignment, EvacuationAssignment.resident_id == Resident.id)
            .filter(Resident.family_id.is_not(None))
        ))
    elif assignment_status == 'unassigned':
        query = query.filter(~Family.id.in_(
            db.session.query(Resident.family_id)
            .join(EvacuationAssignment, EvacuationAssignment.resident_id == Resident.id)
            .filter(Resident.family_id.is_not(None))
        ))

    raw_b_id = str(building_id or '').strip().lower()
    if raw_b_id:
        if raw_b_id in ('unmapped', 'none', 'null'):
            query = query.filter(Family.id.in_(
                db.session.query(Resident.family_id)
                .join(EvacuationAssignment, EvacuationAssignment.resident_id == Resident.id)
                .join(EvacuationCenterRoom, EvacuationAssignment.room_id == EvacuationCenterRoom.id)
                .filter(
                    Resident.family_id.is_not(None),
                    EvacuationCenterRoom.building_id.is_(None),
                )
            ))
        else:
            try:
                parsed_b_id = int(raw_b_id)
                query = query.filter(Family.id.in_(
                    db.session.query(Resident.family_id)
                    .join(EvacuationAssignment, EvacuationAssignment.resident_id == Resident.id)
                    .join(EvacuationCenterRoom, EvacuationAssignment.room_id == EvacuationCenterRoom.id)
                    .filter(
                        Resident.family_id.is_not(None),
                        EvacuationCenterRoom.building_id == parsed_b_id,
                    )
                ))
            except (TypeError, ValueError):
                query = query.filter(false())

    raw_year = str(year or '').strip()
    raw_ry_id = str(roster_year_id or '').strip()
    if raw_ry_id:
        try:
            query = query.filter(Family.roster_year_id == int(raw_ry_id))
        except (TypeError, ValueError):
            pass
    elif raw_year and raw_year.lower() != 'all':
        try:
            target_year = int(raw_year)
            query = query.join(RosterYear, Family.roster_year_id == RosterYear.id).filter(RosterYear.year == target_year)
        except (TypeError, ValueError):
            pass
    elif raw_year.lower() != 'all':
        active_year_id = get_active_roster_year_id()
        if active_year_id is not None:
            query = query.filter(Family.roster_year_id == active_year_id)

    return query


def _family_list_rows(families):
    family_ids = [family.id for family in families]
    if not family_ids:
        return []

    # Pre-warm Barangay and RosterYear in SQLAlchemy's identity map in 2 bulk
    # queries so Family.to_dict(), family.barangay, and Resident.to_dict()
    # never trigger per-row lazy queries.
    barangay_ids = {f.barangay_id for f in families if f.barangay_id is not None}
    barangays_by_id = {
        b.id: b for b in Barangay.query.filter(Barangay.id.in_(barangay_ids)).all()
    } if barangay_ids else {}
    roster_year_ids = {f.roster_year_id for f in families if f.roster_year_id is not None}
    if roster_year_ids:
        RosterYear.query.filter(RosterYear.id.in_(roster_year_ids)).all()

    members = Resident.query.filter(Resident.family_id.in_(family_ids)).order_by(Resident.id.asc()).all()
    members_by_family = defaultdict(list)
    for member in members:
        members_by_family[member.family_id].append(member)

    assignment_rows = (
        db.session.query(
            Resident.family_id,
            EvacuationCenter.id.label('center_id'),
            EvacuationCenter.name,
            EvacuationCenterRoom.id.label('room_id'),
            EvacuationCenterRoom.room_number,
            EvacuationCenterRoom.floor,
            EvacuationCenterRoom.people_spaces,
            EvacuationCenterRoom.building_id,
            EvacuationCenterBuilding.name.label('building_name'),
            func.count(EvacuationAssignment.id),
            func.count(EvacuationAssignment.checked_in_at),
            CenterType.code.label('center_type_code'),
            CenterType.name.label('center_type_name'),
            CenterType.structure_mode.label('structure_mode'),
            BuildingMaterial.name.label('building_material_name'),
        )
        .join(EvacuationAssignment, EvacuationAssignment.resident_id == Resident.id)
        .outerjoin(EvacuationCenterRoom, EvacuationAssignment.room_id == EvacuationCenterRoom.id)
        .join(
            EvacuationCenter,
            or_(
                EvacuationAssignment.evacuation_center_id == EvacuationCenter.id,
                EvacuationCenterRoom.evacuation_center_id == EvacuationCenter.id
            )
        )
        .outerjoin(CenterType, EvacuationCenter.center_type_id == CenterType.id)
        .outerjoin(BuildingMaterial, EvacuationCenter.building_material_id == BuildingMaterial.id)
        .outerjoin(EvacuationCenterBuilding, EvacuationCenterRoom.building_id == EvacuationCenterBuilding.id)
        .filter(Resident.family_id.in_(family_ids))
        .group_by(
            Resident.family_id,
            EvacuationCenter.id,
            EvacuationCenter.name,
            EvacuationCenterRoom.id,
            EvacuationCenterRoom.room_number,
            EvacuationCenterRoom.floor,
            EvacuationCenterRoom.people_spaces,
            EvacuationCenterRoom.building_id,
            EvacuationCenterBuilding.name,
            CenterType.code,
            CenterType.name,
            CenterType.structure_mode,
            BuildingMaterial.name,
        )
        .all()
    )
    assignments_by_family = defaultdict(list)
    for (
        family_id,
        center_id,
        center_name,
        room_id,
        room_number,
        room_floor,
        room_capacity,
        building_id,
        building_name,
        assigned_count,
        checked_in_count,
        center_type_code,
        center_type_name,
        raw_structure_mode,
        building_material_name,
    ) in assignment_rows:
        c_in = int(checked_in_count or 0)
        resolved_code = (center_type_code or 'campus').strip().lower()
        mode_val = (raw_structure_mode or '').strip().lower()
        if mode_val in ('open_area', 'rooms_only', 'buildings_and_rooms'):
            resolved_mode = mode_val
        elif resolved_code == 'single_venue':
            resolved_mode = 'open_area'
        elif resolved_code == 'private_property':
            resolved_mode = 'rooms_only'
        else:
            resolved_mode = 'buildings_and_rooms'

        resolved_b_name = (
            (building_name or f'Building #{building_id}')
            if (resolved_mode == 'buildings_and_rooms' and building_id)
            else None
        )
        assignments_by_family[family_id].append({
            'center_id': center_id,
            'center': center_name,
            'center_type': resolved_code,
            'center_type_name': center_type_name or 'Campus',
            'structure_mode': resolved_mode,
            'building_material': building_material_name or '',
            'building_id': building_id if resolved_mode == 'buildings_and_rooms' else None,
            'building': resolved_b_name,
            'building_name': resolved_b_name,
            'room_id': room_id if resolved_mode != 'open_area' else None,
            'room': room_number if resolved_mode != 'open_area' else None,
            'room_floor': room_floor if resolved_mode != 'open_area' else None,
            'room_capacity': room_capacity,
            'assigned_members': assigned_count,
            'checked_in_members': c_in,
            'is_checked_in': c_in > 0,
            'checkin_status': 'Checked in' if c_in > 0 else 'Not yet arrived',
        })

    result = []
    for family in families:
        family_members = members_by_family.get(family.id, [])
        assignments = assignments_by_family.get(family.id, [])
        head_member = next((m for m in family_members if m.is_head_of_family), None)
        first_member = head_member or (family_members[0] if family_members else None)
        primary_assignment = assignments[0] if assignments else None
        total_checked_in = sum(item['checked_in_members'] for item in assignments)
        is_checked_in = total_checked_in > 0
        barangay_obj = barangays_by_id.get(family.barangay_id) if family.barangay_id is not None else None
        result.append({
            **family.to_dict(),
            'barangay': barangay_obj.name if barangay_obj else (family.barangay.name if family.barangay else None),
            'member_count': len(family_members),
            'resident_count': len(family_members),
            'members': [m.to_dict() for m in family_members],
            'contact_number': family.contact_number or (first_member.contact_number if first_member else None),
            'alternate_contact': next((m.alternate_contact for m in family_members if m.alternate_contact), None),
            'address': next((member.address for member in family_members if member.address), None),
            'remarks': (head_member.remarks if head_member and head_member.remarks else next((m.remarks for m in family_members if m.remarks), None)),
            'assignments': assignments,
            'evacuation_center': ', '.join(dict.fromkeys(item['center'] for item in assignments if item.get('center'))) or None,
            'center_type': ', '.join(dict.fromkeys(item['center_type_name'] for item in assignments if item.get('center_type_name'))) or None,
            'building_material': ', '.join(dict.fromkeys(item['building_material'] for item in assignments if item.get('building_material'))) or None,
            'buildings': ', '.join(dict.fromkeys(
                (item['building'] or 'Unmapped')
                for item in assignments
                if item.get('structure_mode') == 'buildings_and_rooms' and (item.get('building') or item.get('center'))
            )) or None,
            'rooms': ', '.join(dict.fromkeys(
                f"{item['room']} (floor {item['room_floor']})" if item.get('room_floor') is not None else str(item['room'])
                for item in assignments if item.get('room')
            )) or None,
            'current_center_id': primary_assignment['center_id'] if primary_assignment else None,
            'current_center_type': primary_assignment['center_type'] if primary_assignment else None,
            'current_structure_mode': primary_assignment['structure_mode'] if primary_assignment else None,
            'current_building_id': primary_assignment['building_id'] if primary_assignment else None,
            'current_room_id': primary_assignment['room_id'] if primary_assignment else None,
            'current_center': primary_assignment['center'] if primary_assignment else None,
            'current_center_name': primary_assignment['center'] if primary_assignment else None,
            'current_building': primary_assignment['building'] if primary_assignment else None,
            'current_building_name': primary_assignment['building'] if primary_assignment else None,
            'current_room': primary_assignment['room'] if primary_assignment else None,
            'current_room_name': primary_assignment['room'] if primary_assignment else None,
            'current_room_capacity': primary_assignment['room_capacity'] if primary_assignment else None,
            'assigned_members': sum(item['assigned_members'] for item in assignments),
            'checked_in_members': total_checked_in,
            'is_checked_in': is_checked_in,
            'checkin_status': ('Checked in' if is_checked_in else 'Not yet arrived') if assignments else None,
            'is_assigned': bool(assignments),
            'assignment_status': 'Assigned' if assignments else 'Unassigned',
            'evacuation_status': 'Assigned' if assignments else 'Unassigned',
        })
    return result


@families_bp.route('/api/families', methods=['GET'])
@role_required('admin', 'lgu_personnel')
def list_families():
    search = request.args.get('search', '')
    barangay_id = request.args.get('barangay_id', '')
    assignment_status = request.args.get('assignment_status', '')
    building_id = request.args.get('building_id', '')
    sort_by = request.args.get('sort_by', 'family_code')
    direction = request.args.get('direction', 'asc')
    allowed_sorts = {
        'family_code': Family.family_code,
        'head_name': Family.head_name,
        'member_count': Family.member_count,
        'created_at': Family.created_at,
        'evacuation_status': Family.evacuation_status,
        'barangay': Barangay.name,
    }
    sort_column = allowed_sorts.get(sort_by, Family.family_code)
    order = sort_column.desc() if direction == 'desc' else sort_column.asc()
    query = _family_query(
        search,
        barangay_id,
        assignment_status,
        building_id,
        roster_year_id=request.args.get('roster_year_id', ''),
        year=request.args.get('year', ''),
    )

    matching_ids_subq = query.with_entities(Family.id).subquery()
    total = (
        db.session.query(func.count(func.distinct(matching_ids_subq.c.id))).scalar()
    ) or 0
    resident_count = (
        db.session.query(func.count(func.distinct(Resident.id)))
        .filter(Resident.family_id.in_(db.session.query(matching_ids_subq.c.id)))
        .scalar()
    ) or 0
    assigned_family_count = (
        db.session.query(func.count(func.distinct(Family.id)))
        .join(Resident, Resident.family_id == Family.id)
        .join(EvacuationAssignment, EvacuationAssignment.resident_id == Resident.id)
        .filter(Family.id.in_(db.session.query(matching_ids_subq.c.id)))
        .scalar()
    ) or 0
    unassigned_family_count = max(total - assigned_family_count, 0)
    arrived_family_count = (
        db.session.query(func.count(func.distinct(Family.id)))
        .join(Resident, Resident.family_id == Family.id)
        .join(EvacuationAssignment, EvacuationAssignment.resident_id == Resident.id)
        .filter(EvacuationAssignment.checked_in_at.isnot(None))
        .filter(Family.id.in_(db.session.query(matching_ids_subq.c.id)))
        .scalar()
    ) or 0
    arrived_resident_count = (
        db.session.query(func.count(func.distinct(Resident.id)))
        .join(EvacuationAssignment, EvacuationAssignment.resident_id == Resident.id)
        .filter(EvacuationAssignment.checked_in_at.isnot(None))
        .filter(Resident.family_id.in_(db.session.query(matching_ids_subq.c.id)))
        .scalar()
    ) or 0

    if request.args.get('all') == 'true':
        families = query.order_by(order, Family.id.asc()).all()
        return jsonify({
            'items': _family_list_rows(families),
            'total': total,
            'household_count': total,
            'resident_count': resident_count,
            'assigned_family_count': assigned_family_count,
            'unassigned_family_count': unassigned_family_count,
            'arrived_family_count': arrived_family_count,
            'arrived_resident_count': arrived_resident_count,
        })

    try:
        page = max(1, int(request.args.get('page', 1)))
        per_page = min(100, max(1, int(request.args.get('per_page', 20))))
    except (TypeError, ValueError):
        return jsonify({'error': 'page and per_page must be integers'}), 400

    families = query.order_by(order, Family.id.asc()).offset((page - 1) * per_page).limit(per_page).all()
    return jsonify({
        'items': _family_list_rows(families),
        'total': total,
        'household_count': total,
        'resident_count': resident_count,
        'assigned_family_count': assigned_family_count,
        'unassigned_family_count': unassigned_family_count,
            'arrived_family_count': arrived_family_count,
            'arrived_resident_count': arrived_resident_count,
        'page': page,
        'per_page': per_page,
        'pages': (total + per_page - 1) // per_page,
    })


@families_bp.route('/api/families/export', methods=['GET'])
@role_required('admin')
def export_families():
    export_format = request.args.get('format', 'xlsx').strip().lower()
    raw_barangay_id = request.args.get('barangay_id', '')
    target_barangay = _resolve_barangay_by_id(raw_barangay_id)
    query = _family_query(
        request.args.get('search', ''),
        raw_barangay_id,
        request.args.get('assignment_status', ''),
        request.args.get('building_id', ''),
        roster_year_id=request.args.get('roster_year_id', ''),
        year=request.args.get('year', ''),
    )
    families = query.order_by(Family.family_code.asc(), Family.id.asc()).all()
    rows = _family_list_rows(families)

    if export_format == 'csv':
        output = io.StringIO(newline='')
        writer = csv.DictWriter(output, fieldnames=FAMILY_EXPORT_FIELDS)
        writer.writeheader()
        for row in rows:
            writer.writerow({key: row.get(key) or '' for key in FAMILY_EXPORT_FIELDS})
        return Response(
            output.getvalue(),
            mimetype='text/csv; charset=utf-8',
            headers={'Content-Disposition': 'attachment; filename="evacway-masterlist.csv"'},
        )

    # Default to Excel (.xlsx)
    wb = Workbook()

    # Sheet 1: Individual Residents
    ws_residents = wb.active
    ws_residents.title = 'Residents'
    res_headers = [
        'Family Code', 'Head of Family', 'Barangay', 'Family Contact', 'Address',
        'Member Name', 'Relationship', 'Date of Birth', 'Gender',
        'Is PWD', 'Disability Type', 'Is Pregnant', 'Is Lactating',
        'Solo Parent', 'Needs Assistance', 'Medical Notes',
        'Evacuation Center', 'Center Type', 'Building Material', 'Building', 'Room', 'Evacuation Status'
    ]
    ws_residents.append(res_headers)

    for row in rows:
        members = row.get('members') or []
        f_code = row.get('family_code') or ''
        h_name = row.get('head_name') or ''
        b_name = row.get('barangay') or ''
        f_contact = row.get('contact_number') or ''
        f_addr = row.get('address') or ''
        evac_center = row.get('evacuation_center') or 'Unassigned'
        center_type = row.get('center_type') or '—'
        building_material = row.get('building_material') or '—'
        buildings = row.get('buildings') or ''
        rooms = row.get('rooms') or ''
        status = row.get('evacuation_status') or 'unassigned'

        if members:
            for m in members:
                m_name = f"{m.get('first_name', '')} {m.get('middle_name', '') or ''} {m.get('last_name', '')} {m.get('suffix', '') or ''}".strip()
                ws_residents.append([
                    f_code, h_name, b_name, f_contact, f_addr,
                    m_name,
                    m.get('relationship_to_head') or ('Head' if m.get('is_head_of_family') else 'Member'),
                    str(m.get('date_of_birth') or ''),
                    m.get('gender') or '',
                    'Yes' if m.get('is_pwd') else 'No',
                    m.get('disability_type') or '',
                    'Yes' if m.get('is_pregnant') else 'No',
                    'Yes' if m.get('is_lactating') else 'No',
                    'Yes' if m.get('is_solo_parent') else 'No',
                    'Yes' if m.get('needs_assistance') else 'No',
                    m.get('medical_notes') or '',
                    evac_center, center_type, building_material, buildings, rooms, status
                ])
        else:
            ws_residents.append([
                f_code, h_name, b_name, f_contact, f_addr,
                h_name, 'Head', '', '',
                'No', '', 'No', 'No', 'No', 'No', '',
                evac_center, center_type, building_material, buildings, rooms, status
            ])

    # Sheet 2: Households Summary
    ws_households = wb.create_sheet('Families Summary')
    hh_headers = [
        'Family Code', 'Head of Family', 'Barangay', 'Contact Number', 'Address',
        'Total Members', 'Assigned Members', 'Evacuation Center', 'Center Type', 'Building', 'Room', 'Status'
    ]
    ws_households.append(hh_headers)

    for row in rows:
        ws_households.append([
            row.get('family_code') or '',
            row.get('head_name') or '',
            row.get('barangay') or '',
            row.get('contact_number') or '',
            row.get('address') or '',
            row.get('member_count') or 0,
            row.get('assigned_members') or 0,
            row.get('evacuation_center') or 'Unassigned',
            row.get('center_type') or '—',
            row.get('buildings') or '',
            row.get('rooms') or '',
            row.get('evacuation_status') or 'unassigned',
        ])

    output = io.BytesIO()
    wb.save(output)
    export_filename = (
        f'EvacWay-Resident-Masterlist-{_slugify_filename_part(target_barangay.name)}.xlsx'
        if target_barangay
        else 'EvacWay-Resident-Masterlist.xlsx'
    )
    return Response(
        output.getvalue(),
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={'Content-Disposition': f'attachment; filename="{export_filename}"'},
    )


@families_bp.route('/api/families/template', methods=['GET'])
@role_required('admin')
def download_family_template():
    raw_barangay_id = request.args.get('barangay_id', '')
    selected_barangay = _resolve_barangay_by_id(raw_barangay_id)
    if str(raw_barangay_id or '').strip() and not selected_barangay:
        return jsonify({'error': 'Selected barangay was not found.'}), 404

    sample_barangay_name = selected_barangay.name if selected_barangay else 'Poblacion'

    workbook = Workbook()
    sheet = workbook.active
    sheet.title = 'Families'

    # Comprehensive headers supporting both basic demographics and vulnerability tracking
    headers = [
        'Family Code', 'Head of Family', 'Barangay', 'Contact Number', 'Address',
        'Member First Name', 'Member Middle Name', 'Member Last Name', 'Member Contact Number',
        'Date of Birth', 'Gender', 'Relationship to Head',
        'Is PWD', 'Disability Type', 'Is Pregnant', 'Is Lactating',
        'Is Solo Parent', 'Needs Assistance', 'Medical Notes'
    ]
    sheet.append(headers)

    # Sample rows for user guidance
    sheet.append([
        'FAM-001', 'Juan Dela Cruz', sample_barangay_name, '09171234567', 'Purok 1',
        'Juan', '', 'Dela Cruz', '09171234567',
        '1980-05-15', 'Male', 'Head',
        'No', '', 'No', 'No',
        'No', 'No', 'Hypertension'
    ])
    sheet.append([
        'FAM-001', 'Juan Dela Cruz', sample_barangay_name, '09171234567', 'Purok 1',
        'Maria', 'Santos', 'Dela Cruz', '09187654321',
        '1984-08-20', 'Female', 'Spouse',
        'Yes', 'Mobility / Wheelchair', 'No', 'No',
        'No', 'Yes', 'Wheelchair user; needs ramp and ground floor room'
    ])

    # Instructions sheet
    instructions = workbook.create_sheet('Instructions')
    instructions.append(['EvacWay Resident Roster Import Instructions'])
    instructions.append([''])
    if selected_barangay:
        instructions.append([
            f'TARGET BARANGAY: {selected_barangay.name} — Keep the Barangay column set to "{selected_barangay.name}". Rows for other barangays will be flagged and skipped during import.'
        ])
        instructions.append([''])
    instructions.append(['1. STRUCTURE: Each row represents one family member. Repeat family columns (Family Code, Head, Barangay, Address) for all members of the same household.'])
    instructions.append(['2. REQUIRED FIELDS: Family Code, Head of Family, Barangay, Member First Name, Member Last Name.'])
    instructions.append(['3. VULNERABILITY TRACKING (Optional but Recommended):'])
    instructions.append(['   - Is PWD: Yes / No'])
    instructions.append(['   - Disability Type: e.g. Mobility / Wheelchair, Visual, Hearing, Intellectual'])
    instructions.append(['   - Is Pregnant: Yes / No'])
    instructions.append(['   - Is Lactating: Yes / No'])
    instructions.append(['   - Needs Assistance: Yes / No'])
    instructions.append(['   - Medical Notes: Any chronic illness, medication, or special care requirements.'])
    instructions.append(['4. SHELTER MATCHING: Vulnerability flags allow EvacWay to automatically match evacuees to evacuation centers with corresponding Amenities (Wheelchair Ramps, PWD Restrooms, Lactation Spaces, Ground Floor Rooms).'])
    instructions.append(['5. BACKWARD COMPATIBILITY: Files with only the basic 9 columns are still fully accepted.'])

    output = io.BytesIO()
    workbook.save(output)
    template_filename = (
        f'evacway-family-template-{_slugify_filename_part(selected_barangay.name)}.xlsx'
        if selected_barangay
        else 'evacway-family-template.xlsx'
    )
    return Response(
        output.getvalue(),
        mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',
        headers={'Content-Disposition': f'attachment; filename="{template_filename}"'},
    )


def _split_full_name(full_name):
    parts = re.sub(r'\s+', ' ', str(full_name or '').strip()).split(' ')
    if not parts or not parts[0]:
        return None
    return parts[0], ' '.join(parts[1:-1]) or None, parts[-1]


def _member_name(member):
    first_name = str(member.get('first_name') or '').strip()
    middle_name = str(member.get('middle_name') or '').strip() or None
    last_name = str(member.get('last_name') or '').strip()
    suffix = str(member.get('suffix') or '').strip() or None

    if first_name or last_name:
        return first_name, middle_name, last_name, suffix

    parsed = _split_full_name(member.get('full_name'))
    return (*parsed, None) if parsed else (None, None, None, None)


def _parse_optional_bool(value, label):
    if value is None or value == '':
        return False
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)) and value in (0, 1):
        return bool(value)
    normalized = str(value).strip().casefold()
    if normalized in {'true', '1', 'yes', 'y'}:
        return True
    if normalized in {'false', '0', 'no', 'n'}:
        return False
    raise ValueError(f'{label} must be true or false')


def _make_family_code(barangay_name, head_name):
    """
    Generate the standard base Family.family_code when not supplied explicitly.
    Matches the database format generated by routes/residents.py without artificial truncation.
    """
    b_part = re.sub(r'[^A-Za-z0-9]+', '', str(barangay_name or '')).upper() or 'BRGY'
    h_part = re.sub(r'[^A-Za-z0-9]+', '', str(head_name or '')).upper() or 'FAMILY'
    return f'{b_part}-{h_part}'[:90]


def _normalize_suffix(val):
    if not val:
        return None
    s = re.sub(r'[^a-zA-Z0-9]+', '', str(val).strip().casefold())
    return s if s else None


def _normalize_dob(val):
    if not val:
        return None
    if isinstance(val, (date, datetime)):
        return val.date().isoformat() if isinstance(val, datetime) else val.isoformat()
    s = str(val).strip()
    if not s:
        return None
    s = s.split('T')[0].split(' ')[0]
    return s


def _parse_past_dob(val):
    if not val:
        return None
    if isinstance(val, datetime):
        parsed = val.date()
    elif isinstance(val, date):
        parsed = val
    elif isinstance(val, str):
        text = val.strip().split('T')[0].split(' ')[0]
        if not text:
            return None
        try:
            parsed = date.fromisoformat(text)
        except ValueError:
            return None
    else:
        return None
    if parsed >= philippines_now().date() or parsed.year < 1900:
        return None
    return parsed


def _member_matches(m1, m2):
    """
    Compare two members within the same household:
    - first name and last name must match (normalized).
    - middle name compared leniently: if either is missing, matches;
      if both are present, exact match or initial prefix matches.
    - suffix compared where available: if both have suffix, must match (normalized).
    - date of birth compared where available: if both have date of birth, must match (normalized).
    """
    f1 = _normalize_text(m1.get('first_name') if isinstance(m1, dict) else m1.first_name)
    l1 = _normalize_text(m1.get('last_name') if isinstance(m1, dict) else m1.last_name)
    f2 = _normalize_text(m2.get('first_name') if isinstance(m2, dict) else m2.first_name)
    l2 = _normalize_text(m2.get('last_name') if isinstance(m2, dict) else m2.last_name)

    if f1 != f2 or l1 != l2:
        return False

    mid1 = _normalize_text(m1.get('middle_name') if isinstance(m1, dict) else m1.middle_name)
    mid2 = _normalize_text(m2.get('middle_name') if isinstance(m2, dict) else m2.middle_name)

    if mid1 and mid2:
        if not (mid1 == mid2 or mid1.startswith(mid2) or mid2.startswith(mid1)):
            return False

    s1 = _normalize_suffix(m1.get('suffix') if isinstance(m1, dict) else m1.suffix)
    s2 = _normalize_suffix(m2.get('suffix') if isinstance(m2, dict) else m2.suffix)
    if s1 and s2:
        if s1 != s2:
            return False

    dob1 = _normalize_dob(m1.get('date_of_birth') if isinstance(m1, dict) else m1.date_of_birth)
    dob2 = _normalize_dob(m2.get('date_of_birth') if isinstance(m2, dict) else m2.date_of_birth)
    if dob1 and dob2:
        if dob1 != dob2:
            return False

    return True


def _normalize_header(value):
    return re.sub(r'[^a-z0-9]+', '_', str(value or '').strip().casefold()).strip('_')


FAMILY_IMPORT_HEADERS = {
    'household_id': {'household_id', 'family_id', 'household_no', 'household_number'},
    'family_code': {'family_code', 'household_code'},
    'head_name': {'head_of_family', 'head_name', 'household_head_name', 'household_head', 'family_head_name'},
    'barangay': {'barangay', 'barangay_name'},
    'contact_number': {'contact_number', 'contact', 'family_contact', 'mobile_number'},
    'address': {'address', 'purok', 'address_purok'},
    'family_members': {'family_members', 'number_of_family_members', 'family_member_count', 'count_of_family_members'},
    'first_name': {'member_first_name', 'first_name'},
    'middle_name': {'member_middle_name', 'middle_name'},
    'last_name': {'member_last_name', 'last_name'},
    'suffix': {'suffix', 'member_suffix', 'name_suffix'},
    'date_of_birth': {'date_of_birth', 'birthdate', 'birth_date', 'dob'},
    'member_contact': {'member_contact_number', 'member_contact'},
    'gender': {'gender', 'sex'},
    'alternate_contact': {'alternate_contact', 'alt_contact', 'emergency_contact'},
    'relationship_to_head': {'relationship_to_head', 'relation_to_head', 'relationship'},
    'is_head_of_family': {'is_head_of_family', 'is_head', 'head_flag'},
    'is_pwd': {'is_pwd', 'pwd', 'person_with_disability'},
    'disability_type': {'disability_type', 'type_of_disability'},
    'disability_notes': {'disability_notes', 'disability_details'},
    'is_pregnant': {'is_pregnant', 'pregnant'},
    'is_lactating': {'is_lactating', 'lactating', 'breastfeeding'},
    'is_solo_parent': {'is_solo_parent', 'solo_parent', 'single_parent'},
    'needs_assistance': {'needs_assistance', 'assistance_needed', 'requires_assistance'},
    'medical_notes': {'medical_notes', 'medical_condition', 'medical_conditions', 'health_notes'},
    'notes': {'notes', 'additional_notes'},
    'remarks': {'remarks', 'comment', 'comments'},
    'vulnerable_members': {'vulnerable_members', 'vulnerable_count'},
}


def _parse_boolean_cell(val, field_label, row_number, warnings_list):
    """Parse boolean values (Yes/No/True/False/1/0, case-insensitive).
    Invalid non-empty values log a row warning and return None without crashing.
    """
    if val is None:
        return None
    if isinstance(val, bool):
        return val
    if isinstance(val, (int, float)):
        if val == 1:
            return True
        if val == 0:
            return False
    s = str(val).strip().casefold()
    if not s:
        return None
    if s in {'true', 't', 'yes', 'y', '1'}:
        return True
    if s in {'false', 'f', 'no', 'n', '0'}:
        return False
    warnings_list.append(
        f'Row {row_number}: Invalid value "{val}" for {field_label}. Expected Yes/No, True/False, or 1/0.'
    )
    return None


def _normalize_contact_cell(val):
    """Read contact cells (family contact, member contact, alternate contact) as text.
    If a numeric cell has 10 digits and starts with 9, restore the leading 0.
    Do not change numbers that start with + or 63.
    """
    if val is None:
        return ''
    if isinstance(val, float) and val.is_integer():
        s = str(int(val)).strip()
    elif isinstance(val, int) and not isinstance(val, bool):
        s = str(val).strip()
    else:
        s = str(val).strip()

    if not s:
        return ''

    # Do not change numbers that start with + or 63
    if s.startswith('+') or s.startswith('63'):
        return s

    digits_only = re.sub(r'\D', '', s)
    if len(digits_only) == 10 and digits_only.startswith('9'):
        return '0' + digits_only

    return s



def _compute_resident_fill(dm, fm):
    """Compare matched database resident with file member dictionary.
    Returns dict of {field_name: new_value} for fields that are currently blank or false/empty in the database.
    Never overwrites a field that already has a value.
    """
    updates = {}
    text_fields = [
        'gender', 'suffix', 'alternate_contact', 'relationship_to_head',
        'disability_type', 'disability_notes', 'medical_notes', 'notes',
        'remarks', 'vulnerable_members', 'address', 'contact_number',
    ]
    for tf in text_fields:
        file_val = fm.get(tf)
        if file_val is not None and str(file_val).strip() != '':
            db_val = getattr(dm, tf, None)
            if db_val is None or str(db_val).strip() == '':
                updates[tf] = str(file_val).strip()

    file_dob = fm.get('date_of_birth')
    if file_dob:
        db_dob = getattr(dm, 'date_of_birth', None)
        if db_dob is None:
            iso_str = file_dob.isoformat() if isinstance(file_dob, (date, datetime)) else str(file_dob)
            updates['date_of_birth'] = iso_str

    bool_fields = [
        'is_pwd', 'is_pregnant', 'is_lactating', 'is_solo_parent', 'needs_assistance'
    ]
    for bf in bool_fields:
        file_val = fm.get(bf)
        if file_val is True:
            db_val = getattr(dm, bf, None)
            if db_val is None or db_val is False:
                updates[bf] = True

    return updates


def _make_resident_model(member, family, head_name, barangay_name, default_address, uploaded_by):
    """Instantiate a new Resident model populated with all supported personal and vulnerability fields."""
    is_head = _normalize_text(member.get('full_name', '')) == _normalize_text(head_name)
    dob_val = _parse_past_dob(member.get('date_of_birth'))

    rel = member.get('relationship_to_head')
    if not rel and is_head:
        rel = 'Household Head'

    is_head_flag = member.get('is_head_of_family')
    if is_head_flag is None:
        is_head_flag = is_head

    return Resident(
        family_id=family.id,
        first_name=member['first_name'],
        middle_name=member.get('middle_name'),
        last_name=member['last_name'],
        suffix=member.get('suffix'),
        date_of_birth=dob_val,
        gender=member.get('gender'),
        alternate_contact=member.get('alternate_contact'),
        relationship_to_head=rel,
        is_head_of_family=bool(is_head_flag),
        is_pwd=bool(member.get('is_pwd')),
        disability_type=member.get('disability_type'),
        disability_notes=member.get('disability_notes'),
        is_pregnant=bool(member.get('is_pregnant')),
        is_lactating=bool(member.get('is_lactating')),
        is_solo_parent=bool(member.get('is_solo_parent')),
        needs_assistance=bool(member.get('needs_assistance')),
        medical_notes=member.get('medical_notes'),
        notes=member.get('notes'),
    )


def _empty_preview_result(errors=None, target_barangay=None):
    return {
        'families': [],
        'errors': errors or [],
        'warnings': [],
        'rows': 0,
        'barangay_rows': 0,
        'new_households': 0,
        'updated_households': 0,
        'skipped_households': 0,
        'new_members_to_add': 0,
        'members_to_fill': 0,
        'previous_year': None,
        'returning_unchanged_households': 0,
        'returning_changed_households': 0,
        'brand_new_households': 0,
        'other_barangay_rows': [],
        'other_barangay_skipped': 0,
        'target_barangay': {
            'id': target_barangay.id,
            'name': target_barangay.name,
        } if target_barangay else None,
        'can_import': False,
    }


def _preview_family_workbook(file_storage, target_barangay=None):
    filename = str(file_storage.filename or '')
    if filename.casefold().endswith('.xls'):
        return _empty_preview_result(
            errors=[{'row': 0, 'message': 'Please save the file as .xlsx and upload again.'}],
            target_barangay=target_barangay,
        )
    if not filename.casefold().endswith('.xlsx'):
        return _empty_preview_result(
            errors=[{'row': 0, 'message': 'Upload an Excel (.xlsx) file.'}],
            target_barangay=target_barangay,
        )

    try:
        workbook = load_workbook(io.BytesIO(file_storage.read()), read_only=True, data_only=True)
        worksheet = workbook.active
        values = worksheet.iter_rows(values_only=True)
        headers = next(values, None)
    except Exception:
        return _empty_preview_result(
            errors=[{'row': 0, 'message': 'The workbook could not be read.'}],
            target_barangay=target_barangay,
        )

    if not headers:
        return _empty_preview_result(
            errors=[{'row': 1, 'message': 'The worksheet is empty.'}],
            target_barangay=target_barangay,
        )

    column_indexes = {}
    for index, header in enumerate(headers):
        normalized = _normalize_header(header)
        for field, aliases in FAMILY_IMPORT_HEADERS.items():
            if normalized in aliases:
                column_indexes[field] = index

    required = {'head_name', 'first_name', 'last_name'}
    if target_barangay is None:
        required.add('barangay')
    missing = sorted(required - set(column_indexes))
    if missing:
        return _empty_preview_result(
            errors=[{'row': 1, 'message': f'Missing required columns: {", ".join(missing)}'}],
            target_barangay=target_barangay,
        )

    errors = []
    warnings = []
    families_by_key = {}
    other_barangay_rows = []
    row_count = 0
    barangay_row_count = 0

    def _clean_cell(val):
        if val is None:
            return ''
        if isinstance(val, float) and val.is_integer():
            return str(int(val))
        if isinstance(val, int) and not isinstance(val, bool):
            return str(val)
        s = str(val).strip()
        if '  ' in s or '\t' in s or '\n' in s:
            return WHITESPACE_RE.sub(' ', s)
        return s

    # Cache column index lookups to avoid repeated dictionary lookups per row
    idx_household_id = column_indexes.get('household_id')
    idx_family_code = column_indexes.get('family_code')
    idx_head_name = column_indexes.get('head_name')
    idx_barangay = column_indexes.get('barangay')
    idx_address = column_indexes.get('address')
    idx_first_name = column_indexes.get('first_name')
    idx_middle_name = column_indexes.get('middle_name')
    idx_last_name = column_indexes.get('last_name')
    idx_suffix = column_indexes.get('suffix')
    idx_dob = column_indexes.get('date_of_birth')
    idx_fam_members = column_indexes.get('family_members')
    idx_contact = column_indexes.get('contact_number')
    idx_alt_contact = column_indexes.get('alternate_contact')
    idx_rel = column_indexes.get('relationship_to_head')
    idx_is_head = column_indexes.get('is_head_of_family')
    idx_is_pwd = column_indexes.get('is_pwd')
    idx_disability_type = column_indexes.get('disability_type')
    idx_disability_notes = column_indexes.get('disability_notes')
    idx_is_pregnant = column_indexes.get('is_pregnant')
    idx_is_lactating = column_indexes.get('is_lactating')
    idx_is_solo_parent = column_indexes.get('is_solo_parent')
    idx_needs_assistance = column_indexes.get('needs_assistance')
    idx_medical_notes = column_indexes.get('medical_notes')
    idx_notes = column_indexes.get('notes')
    idx_remarks = column_indexes.get('remarks')
    idx_vulnerable = column_indexes.get('vulnerable_members')
    idx_gender = column_indexes.get('gender')
    idx_member_contact = column_indexes.get('member_contact')

    def cell_at(row, idx):
        if idx is None or idx >= len(row):
            return ''
        return _clean_cell(row[idx])

    def cell_raw_at(row, idx):
        if idx is None or idx >= len(row):
            return None
        return row[idx]

    def cell_contact_at(row, idx):
        if idx is None or idx >= len(row):
            return ''
        return _normalize_contact_cell(row[idx])

    # Pre-fetch all barangays once into a case-insensitive lookup table to avoid N database queries in loop
    all_barangays = Barangay.query.all()
    barangays_by_name = {b.name.strip().casefold(): b for b in all_barangays}

    for row_number, row in enumerate(values, start=2):
        if not row or not any(value is not None and str(value).strip() for value in row):
            continue
        row_count += 1
        household_id = cell_at(row, idx_household_id)
        explicit_code = cell_at(row, idx_family_code) or household_id
        head_name = cell_at(row, idx_head_name)
        barangay_name = cell_at(row, idx_barangay)
        address = cell_at(row, idx_address)
        first_name = cell_at(row, idx_first_name)
        middle_name = cell_at(row, idx_middle_name)
        last_name = cell_at(row, idx_last_name)
        suffix = cell_at(row, idx_suffix) or None
        raw_dob = cell_raw_at(row, idx_dob)
        dob = None
        if raw_dob is not None and str(raw_dob).strip():
            parsed_dob = _parse_past_dob(raw_dob)
            if parsed_dob is None:
                warnings.append(
                    f'Row {row_number}: Invalid or non-past date of birth "{raw_dob}", left blank.'
                )
            else:
                dob = parsed_dob.isoformat()
        raw_fam_count = cell_at(row, idx_fam_members)

        if target_barangay is not None:
            if barangay_name and not _barangay_names_match(barangay_name, target_barangay.name, all_barangays):
                other_barangay_rows.append({
                    'row': row_number,
                    'barangay': barangay_name,
                    'head_name': head_name or '',
                    'member_name': ' '.join(
                        part for part in (first_name, middle_name, last_name, suffix) if part
                    ),
                    'family_code': explicit_code or '',
                })
                continue
            barangay_name = target_barangay.name

        barangay_row_count += 1

        missing_fields = [
            label for value, label in (
                (head_name, 'Head of Family'),
                (barangay_name, 'Barangay'),
                (first_name, 'Member First Name'),
                (last_name, 'Member Last Name'),
            ) if not value
        ]
        if missing_fields:
            errors.append({'row': row_number, 'message': f'Missing required values: {", ".join(missing_fields)}'})
            continue

        if target_barangay is not None:
            barangay = target_barangay
        else:
            barangay = barangays_by_name.get(barangay_name.casefold())
            if not barangay:
                errors.append({'row': row_number, 'message': f'Barangay "{barangay_name}" has not been added yet. Add it in the Barangays tab first.'})
                continue

        if explicit_code:
            family_code = explicit_code
            import_key = ('code', explicit_code.casefold())
        else:
            family_code = _make_family_code(barangay.name, head_name)
            import_key = ('derived', barangay.id, _normalize_text(head_name))

        if len(family_code) > 90 or len(head_name) > 150:
            errors.append({'row': row_number, 'message': 'Family Code or Head of Family exceeds maximum allowed length.'})
            continue

        row_contact = cell_contact_at(row, idx_contact) or None
        gender = cell_at(row, idx_gender) or None
        alternate_contact = cell_contact_at(row, idx_alt_contact) or None
        relationship_to_head = cell_at(row, idx_rel) or None
        is_head_flag = _parse_boolean_cell(cell_raw_at(row, idx_is_head), 'Is Head of Family', row_number, warnings)
        is_pwd = _parse_boolean_cell(cell_raw_at(row, idx_is_pwd), 'Is PWD', row_number, warnings)
        disability_type = cell_at(row, idx_disability_type) or None
        disability_notes = cell_at(row, idx_disability_notes) or None
        is_pregnant = _parse_boolean_cell(cell_raw_at(row, idx_is_pregnant), 'Is Pregnant', row_number, warnings)
        is_lactating = _parse_boolean_cell(cell_raw_at(row, idx_is_lactating), 'Is Lactating', row_number, warnings)
        is_solo_parent = _parse_boolean_cell(cell_raw_at(row, idx_is_solo_parent), 'Is Solo Parent', row_number, warnings)
        needs_assistance = _parse_boolean_cell(cell_raw_at(row, idx_needs_assistance), 'Needs Assistance', row_number, warnings)
        medical_notes = cell_at(row, idx_medical_notes) or None
        notes = cell_at(row, idx_notes) or None
        remarks = cell_at(row, idx_remarks) or None
        vulnerable_members = cell_at(row, idx_vulnerable) or None
        member_contact = cell_contact_at(row, idx_member_contact) or None

        length_checks = (
            (first_name, 100, 'Member First Name'),
            (middle_name, 100, 'Member Middle Name'),
            (last_name, 100, 'Member Last Name'),
            (suffix, 20, 'Suffix'),
            (gender, 20, 'Gender'),
            (row_contact, 20, 'Contact Number'),
            (member_contact, 20, 'Member Contact'),
            (alternate_contact, 50, 'Alternate Contact'),
            (relationship_to_head, 50, 'Relationship to Head'),
            (disability_type, 100, 'Disability Type'),
            (address, 255, 'Address'),
            (vulnerable_members, 255, 'Vulnerable Members'),
        )
        length_errors = [
            f'{label} exceeds maximum length of {max_len} characters'
            for val, max_len, label in length_checks
            if val and len(val) > max_len
        ]
        if length_errors:
            errors.append({'row': row_number, 'message': '; '.join(length_errors) + '.'})
            continue

        existing_group = families_by_key.get(import_key)
        if existing_group is None:
            metadata = {
                'family_code': family_code,
                'has_explicit_code': bool(explicit_code),
                'head_name': head_name,
                'barangay_id': barangay.id,
                'barangay': barangay.name,
                'contact_number': row_contact or member_contact,
                'address': address or None,
                'remarks': remarks,
                'vulnerable_members': vulnerable_members,
                'declared_count': int(raw_fam_count) if (raw_fam_count and raw_fam_count.isdigit()) else None,
                'members': [],
                'source_rows': [row_number],
            }
            families_by_key[import_key] = metadata
            existing_group = metadata
        else:
            existing_group['source_rows'].append(row_number)
            # Rule: If two different-looking households in the file resolve to the same derived key, show a warning and do not merge them silently.
            if existing_group['barangay_id'] != barangay.id:
                errors.append({'row': row_number, 'message': f'Rows sharing Family Code "{family_code}" have different barangays.'})
                continue
            if _normalize_text(existing_group['head_name']) != _normalize_text(head_name):
                warnings.append(
                    f'Rows for "{head_name}" and "{existing_group["head_name"]}" in {barangay.name} look like the same household, so they were grouped together. Please check.'
                )
            if existing_group.get('declared_count') is None and raw_fam_count and raw_fam_count.isdigit():
                existing_group['declared_count'] = int(raw_fam_count)
            # Backfill household-level fields if earlier rows left them blank
            if not existing_group.get('contact_number') and (row_contact or member_contact):
                existing_group['contact_number'] = row_contact or member_contact
            if not existing_group.get('address') and address:
                existing_group['address'] = address
            if not existing_group.get('remarks') and remarks:
                existing_group['remarks'] = remarks
            if not existing_group.get('vulnerable_members') and vulnerable_members:
                existing_group['vulnerable_members'] = vulnerable_members

        member_name = ' '.join(part for part in (first_name, middle_name, last_name, suffix) if part)
        member_dict = {
            'first_name': first_name,
            'middle_name': middle_name or None,
            'last_name': last_name,
            'suffix': suffix,
            'date_of_birth': dob,
            'full_name': member_name,
            'contact_number': member_contact or row_contact or existing_group['contact_number'],
            'address': address or existing_group['address'],
            'gender': gender,
            'alternate_contact': alternate_contact,
            'relationship_to_head': relationship_to_head,
            'is_head_of_family': is_head_flag,
            'is_pwd': is_pwd,
            'disability_type': disability_type,
            'disability_notes': disability_notes,
            'is_pregnant': is_pregnant,
            'is_lactating': is_lactating,
            'is_solo_parent': is_solo_parent,
            'needs_assistance': needs_assistance,
            'medical_notes': medical_notes,
            'notes': notes,
            'remarks': remarks or existing_group['remarks'],
            'vulnerable_members': vulnerable_members or existing_group['vulnerable_members'],
            'row': row_number,
        }

        # Rule: If the same first + last name appears twice inside one household in the file, do not merge them. Show a warning so I can review it.
        has_dup_in_file = any(
            _member_matches(item, member_dict)
            for item in existing_group['members']
        )
        if has_dup_in_file:
            warnings.append(
                f'"{member_name}" appears twice in the household of "{head_name}" (row {row_number}). Both rows were kept. Please check.'
            )

        existing_group['members'].append(member_dict)

    families = list(families_by_key.values())

    # Validate household row counts against "Family Members" declared count
    for family in families:
        if family.get('declared_count') is not None and family['declared_count'] != len(family['members']):
            warnings.append(
                f'The file says "{family["head_name"]}" has {family["declared_count"]} family members, but {len(family["members"])} row(s) were found.'
            )

        # Backfill household-level fields onto any earlier member rows that left them blank
        for m in family['members']:
            if not m.get('contact_number') and family.get('contact_number'):
                m['contact_number'] = family['contact_number']
            if not m.get('address') and family.get('address'):
                m['address'] = family['address']
            if not m.get('remarks') and family.get('remarks'):
                m['remarks'] = family['remarks']
            if not m.get('vulnerable_members') and family.get('vulnerable_members'):
                m['vulnerable_members'] = family['vulnerable_members']

        family['auto_add_head'] = False

    # -------------------------------------------------------------------------
    # CLASSIFY AGAINST ACTIVE-YEAR DATABASE: NEW / UPDATED / SKIPPED / CONFLICT
    # Eager load residents and barangays to prevent N+1 queries during matching.
    # Also compare new families against the most recent previous archived year
    # so admins see which households are returning unchanged vs updated vs brand new.
    # -------------------------------------------------------------------------
    active_year_row = (
        RosterYear.query.filter_by(is_active=True)
        .order_by(RosterYear.year.desc())
        .first()
    )
    active_year_id = active_year_row.id if active_year_row else None

    db_fam_query = Family.query.options(
        selectinload(Family.residents),
        joinedload(Family.barangay)
    )
    if active_year_id is not None:
        db_fam_query = db_fam_query.filter(Family.roster_year_id == active_year_id)
    db_families = db_fam_query.all()
    db_by_code = {f.family_code.casefold(): f for f in db_families}
    db_by_head_brgy = {(f.barangay_id, _normalize_text(f.head_name)): f for f in db_families}

    prev_year_row = None
    prev_by_code = {}
    prev_by_head_brgy = {}
    if active_year_row is not None:
        prev_year_row = (
            RosterYear.query.filter(RosterYear.year < active_year_row.year)
            .order_by(RosterYear.year.desc())
            .first()
        )
        if prev_year_row is not None:
            prev_families = (
                Family.query.options(
                    selectinload(Family.residents),
                    joinedload(Family.barangay),
                )
                .filter(Family.roster_year_id == prev_year_row.id)
                .all()
            )
            prev_by_code = {f.family_code.casefold(): f for f in prev_families}
            prev_by_head_brgy = {(f.barangay_id, _normalize_text(f.head_name)): f for f in prev_families}

    for family in families:
        code_str = family['family_code'].strip()
        matched_db = None

        # 1. Primary key: Family code
        if code_str.casefold() in db_by_code:
            candidate = db_by_code[code_str.casefold()]
            same_head = _normalize_text(candidate.head_name) == _normalize_text(family['head_name'])
            same_brgy = candidate.barangay_id == family['barangay_id']

            if same_head and same_brgy:
                matched_db = candidate
            else:
                # Real conflict: family code matches BUT head or barangay is different
                cand_brgy_name = candidate.barangay.name if candidate.barangay else ''
                errors.append({
                    'row': family['source_rows'][0],
                    'message': (
                        f'Family code "{family["family_code"]}" already belongs to "{candidate.head_name}" in {cand_brgy_name}, '
                        f'but this file uses it for "{family["head_name"]}" in {family["barangay"]}. Please correct the family code in the file.'
                    )
                })
                family['status'] = 'conflict'
                family['db_family_id'] = candidate.id
                family['new_members'] = []
                family['members_to_fill'] = []
                continue
        else:
            # 2. Secondary check: Head + Barangay
            head_key = (family['barangay_id'], _normalize_text(family['head_name']))
            if head_key in db_by_head_brgy:
                candidate = db_by_head_brgy[head_key]
                # Head + barangay match BUT the family code is different: do not auto-merge
                warnings.append(
                    f'The household of "{family["head_name"]}" in {family["barangay"]} is already registered under a different family code ("{family["family_code"]}" vs "{candidate.family_code}"). This household was not changed. Please check it.'
                )
                family['status'] = 'skipped'
                family['db_family_id'] = candidate.id
                family['new_members'] = []
                family['members_to_fill'] = []
                family['existing_members'] = [r.get_full_name() for r in candidate.residents]
                continue

        if matched_db:
            # Matched existing household: check members and compute fields to fill
            db_residents = matched_db.residents
            new_members_for_household = []
            members_to_fill_for_household = []

            for fm in family['members']:
                matched_dm = next((dm for dm in db_residents if _member_matches(fm, dm)), None)
                if matched_dm is None:
                    new_members_for_household.append(fm)
                else:
                    upd = _compute_resident_fill(matched_dm, fm)
                    if upd:
                        members_to_fill_for_household.append({
                            'resident_id': matched_dm.id,
                            'name': matched_dm.get_full_name(),
                            'updates': upd,
                        })

            family['db_family_id'] = matched_db.id
            family['new_members'] = new_members_for_household
            family['members_to_fill'] = members_to_fill_for_household
            family['existing_members'] = [r.get_full_name() for r in db_residents]

            # A household with no new members but with blank fields to fill must NOT be "skipped"
            if new_members_for_household or members_to_fill_for_household:
                family['status'] = 'updated'
            else:
                family['status'] = 'skipped'
        else:
            family['status'] = 'new'
            family['db_family_id'] = None
            family['new_members'] = family['members']
            family['members_to_fill'] = []
            family['existing_members'] = []

            # Only auto-add a head resident on NEW families when the head is not listed
            # (and no row is already flagged as Household Head).
            has_head_row = any(
                _normalize_text(m['full_name']) == _normalize_text(family['head_name'])
                or _normalize_text(f"{m['first_name']} {m['last_name']}") == _normalize_text(family['head_name'])
                or m.get('is_head_of_family') is True
                for m in family['members']
            )
            if not has_head_row:
                family['auto_add_head'] = True
                warnings.append(
                    f'The head "{family["head_name"]}" is not listed as a member row. A record for the head will be added automatically.'
                )

            # Compare against most recent archived year so admins know returning vs brand-new families
            prev_match = prev_by_code.get(code_str.casefold()) or prev_by_head_brgy.get(
                (family['barangay_id'], _normalize_text(family['head_name']))
            )
            if prev_match is not None:
                prev_residents = prev_match.residents or []
                same_member_count = len(prev_residents) == len(family['members'])
                all_members_matched = True
                has_member_changes = False
                for fm in family['members']:
                    matched_pm = next((pm for pm in prev_residents if _member_matches(fm, pm)), None)
                    if matched_pm is None:
                        all_members_matched = False
                        break
                    if _compute_resident_fill(matched_pm, fm):
                        has_member_changes = True
                same_contact = _normalize_text(prev_match.contact_number) == _normalize_text(family.get('contact_number'))
                same_address = _normalize_text(prev_match.address) == _normalize_text(family.get('address'))
                family['previous_year_family_id'] = prev_match.id
                family['previous_year_match'] = (
                    'unchanged'
                    if (same_member_count and all_members_matched and not has_member_changes and same_contact and same_address)
                    else 'changed'
                )
            else:
                family['previous_year_family_id'] = None
                family['previous_year_match'] = None

        family['member_count'] = len(family['members'])

    new_households = sum(1 for f in families if f.get('status') == 'new')
    updated_households = sum(1 for f in families if f.get('status') == 'updated')
    skipped_households = sum(1 for f in families if f.get('status') == 'skipped')
    new_members_to_add = sum(len(f.get('new_members', [])) for f in families if f.get('status') == 'updated')
    members_to_fill = sum(len(f.get('members_to_fill', [])) for f in families)
    returning_unchanged_households = sum(
        1 for f in families if f.get('status') == 'new' and f.get('previous_year_match') == 'unchanged'
    )
    returning_changed_households = sum(
        1 for f in families if f.get('status') == 'new' and f.get('previous_year_match') == 'changed'
    )
    brand_new_households = sum(
        1 for f in families if f.get('status') == 'new' and f.get('previous_year_match') is None
    )

    if prev_year_row is not None and (returning_unchanged_households > 0 or returning_changed_households > 0):
        warnings.append(
            f'Compared with archived {prev_year_row.year} roster: '
            f'{returning_unchanged_households} unchanged, '
            f'{returning_changed_households} with updates, '
            f'{brand_new_households} brand-new household(s). '
            f'Existing resident login accounts will automatically relink to {active_year_row.year}.'
        )

    if skipped_households > 0:
        warnings.insert(
            0,
            f'{skipped_households} household{"" if skipped_households == 1 else "s"} are already registered with the same members. They will be left unchanged.'
        )

    if other_barangay_rows and target_barangay is not None:
        other_names = list(dict.fromkeys(r['barangay'] for r in other_barangay_rows if r.get('barangay')))
        warnings.insert(
            0,
            (
                f'{len(other_barangay_rows)} row{"" if len(other_barangay_rows) == 1 else "s"} '
                f'belonged to another barangay ({", ".join(other_names)}) and will be skipped. '
                f'Only rows for Barangay {target_barangay.name} are included.'
            )
        )

    can_import = (len(errors) == 0 and (new_households > 0 or new_members_to_add > 0 or members_to_fill > 0))

    serialized_families = [
        {
            'family_code': f['family_code'],
            'head_name': f['head_name'],
            'barangay': f['barangay'],
            'barangay_id': f['barangay_id'],
            'contact_number': f['contact_number'],
            'address': f['address'],
            'remarks': f.get('remarks'),
            'vulnerable_members': f.get('vulnerable_members'),
            'member_count': f['member_count'],
            'status': f.get('status', 'new'),
            'auto_add_head': bool(f.get('auto_add_head')),
            'db_family_id': f.get('db_family_id'),
            'new_members': f.get('new_members', []),
            'members_to_fill': f.get('members_to_fill', []),
            'existing_members': f.get('existing_members', []),
            'members': f.get('members', []),
            'previous_year_family_id': f.get('previous_year_family_id'),
            'previous_year_match': f.get('previous_year_match'),
        }
        for f in families
    ]

    return {
        'families': serialized_families,
        'errors': errors,
        'warnings': warnings,
        'rows': row_count,
        'barangay_rows': barangay_row_count,
        'new_households': new_households,
        'updated_households': updated_households,
        'skipped_households': skipped_households,
        'new_members_to_add': new_members_to_add,
        'members_to_fill': members_to_fill,
        'previous_year': prev_year_row.year if prev_year_row else None,
        'returning_unchanged_households': returning_unchanged_households,
        'returning_changed_households': returning_changed_households,
        'brand_new_households': brand_new_households,
        'other_barangay_rows': other_barangay_rows,
        'other_barangay_skipped': len(other_barangay_rows),
        'target_barangay': {
            'id': target_barangay.id,
            'name': target_barangay.name,
        } if target_barangay else None,
        'can_import': can_import,
    }


def _relink_previous_year_resident_accounts(prev_family_id, new_member_pairs):
    """When a returning family is imported into a new active year, relink existing ResidentAccounts."""
    if not prev_family_id or not new_member_pairs:
        return 0
    prev_residents = Resident.query.filter_by(family_id=prev_family_id).all()
    if not prev_residents:
        return 0
    prev_res_ids = [r.id for r in prev_residents]
    accounts_by_res_id = {
        acct.resident_id: acct
        for acct in ResidentAccount.query.filter(ResidentAccount.resident_id.in_(prev_res_ids)).all()
    }
    if not accounts_by_res_id:
        return 0
    relinked = 0
    for member_dict, new_res in new_member_pairs:
        matched_prev = next((pr for pr in prev_residents if _member_matches(member_dict, pr)), None)
        if matched_prev and matched_prev.id in accounts_by_res_id:
            accounts_by_res_id[matched_prev.id].resident_id = new_res.id
            relinked += 1
    return relinked


FAMILY_LEVEL_FILL_FIELDS = {'address', 'contact_number', 'remarks', 'vulnerable_members'}


def _parse_uploader_id(raw_identity):
    try:
        return int(str(raw_identity).strip())
    except (TypeError, ValueError):
        return None


def _commit_preview_families(preview, active_year, uploader_identity):
    """Apply a validated import preview inside the active DB transaction."""
    uploader_id = _parse_uploader_id(uploader_identity)
    created_count = 0
    updated_count = 0
    skipped_count = 0
    residents_created = 0
    members_filled_count = 0
    affected_barangay_ids = set()

    for item in preview['families']:
        status = item.get('status')
        if status == 'new':
            family = Family(
                roster_year_id=active_year.id,
                barangay_id=item['barangay_id'],
                family_code=item['family_code'],
                head_name=item['head_name'],
                member_count=len(item['members']),
                contact_number=item.get('contact_number'),
                address=item.get('address'),
                remarks=item.get('remarks'),
                vulnerable_members=item.get('vulnerable_members'),
                uploaded_by=uploader_id,
                evacuation_status='Unassigned',
            )
            db.session.add(family)
            db.session.flush()
            affected_barangay_ids.add(item['barangay_id'])

            created_pairs = []
            for member in item['members']:
                res = _make_resident_model(
                    member, family, item['head_name'], item['barangay'], item.get('address'), uploader_id
                )
                db.session.add(res)
                created_pairs.append((member, res))
                residents_created += 1

            if item.get('auto_add_head'):
                head_res = _build_head_resident_from_name(family.id, item['head_name'])
                db.session.add(head_res)
                created_pairs.append(({
                    'first_name': head_res.first_name,
                    'middle_name': head_res.middle_name,
                    'last_name': head_res.last_name,
                    'full_name': head_res.get_full_name(),
                }, head_res))
                residents_created += 1

            db.session.flush()
            if item.get('previous_year_family_id'):
                _relink_previous_year_resident_accounts(item['previous_year_family_id'], created_pairs)
            _sync_household_and_barangay(family)
            created_count += 1

        elif status == 'updated':
            family = db.session.get(Family, item['db_family_id'])
            if not family:
                continue
            affected_barangay_ids.add(family.barangay_id)

            for member in item.get('new_members', []):
                res = _make_resident_model(
                    member, family, family.head_name, item['barangay'], item.get('address'), uploader_id
                )
                db.session.add(res)
                residents_created += 1

            for fill in item.get('members_to_fill', []):
                res = db.session.get(Resident, fill['resident_id'])
                if res:
                    for field, val in fill.get('updates', {}).items():
                        if field in FAMILY_LEVEL_FILL_FIELDS:
                            current_fam_val = getattr(family, field, None)
                            if current_fam_val is None or str(current_fam_val).strip() == '':
                                setattr(family, field, val)
                            continue
                        if field == 'date_of_birth':
                            val = _parse_past_dob(val)
                        setattr(res, field, val)
                    members_filled_count += 1

            db.session.flush()
            _sync_household_and_barangay(family)
            updated_count += 1

        elif status == 'skipped':
            skipped_count += 1

    for bid in affected_barangay_ids:
        _sync_barangay_population(bid)

    return {
        'created_count': created_count,
        'updated_count': updated_count,
        'skipped_count': skipped_count,
        'residents_created': residents_created,
        'members_filled_count': members_filled_count,
    }


@families_bp.route('/api/families/import', methods=['POST'])
@role_required('admin')
def import_families():
    file_storage = request.files.get('file')
    if not file_storage:
        return jsonify({'error': 'Choose an .xlsx file to import.'}), 400

    filename = str(file_storage.filename or '')
    if filename.casefold().endswith('.xls'):
        return jsonify({'error': 'Please save the file as .xlsx and upload again.'}), 400
    if not filename.casefold().endswith('.xlsx'):
        return jsonify({'error': 'Upload an Excel (.xlsx) file.'}), 400

    file_bytes = file_storage.read()
    if len(file_bytes) == 0:
        return jsonify({'error': 'The uploaded file is empty.'}), 400
    file_storage.seek(0)

    raw_barangay_id = request.form.get('barangay_id', '').strip()
    target_barangay = None
    if raw_barangay_id:
        target_barangay = _resolve_barangay_by_id(raw_barangay_id)
        if not target_barangay:
            return jsonify({'error': 'Selected barangay was not found.'}), 400

    preview = _preview_family_workbook(file_storage, target_barangay=target_barangay)
    commit_requested = str(request.form.get('commit', '')).casefold() == 'true'

    if not commit_requested:
        return jsonify(preview), 200
    if not preview['can_import']:
        return jsonify({**preview, 'error': 'Resolve all import errors or ensure there are new records to commit.'}), 400

    active_year = get_or_create_active_year()
    if not active_year:
        return jsonify({'error': 'No active roster year found. Please configure an active roster year first.'}), 400

    try:
        counts = _commit_preview_families(preview, active_year, get_jwt_identity())
        created_count = counts['created_count']
        updated_count = counts['updated_count']
        skipped_count = counts['skipped_count']
        residents_created = counts['residents_created']
        members_filled_count = counts['members_filled_count']

        log_action = (
            f'Imported Excel roster: {created_count} created, {updated_count} updated '
            f'({residents_created} residents added, {members_filled_count} members with blank fields filled), '
            f'{skipped_count} skipped'
        )[:255]
        db.session.add(SystemLog(
            user_id=_parse_uploader_id(get_jwt_identity()),
            action=log_action,
        ))
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': f'Import failed: {str(e)}'}), 500

    return jsonify({
        'message': f'Import completed: {created_count} created, {updated_count} updated, {skipped_count} skipped.',
        'families_created': created_count,
        'families_updated': updated_count,
        'families_skipped': skipped_count,
        'residents_created': residents_created,
        'members_filled': members_filled_count,
        'failed_rows': 0,
    }), 201


# ---------------------------------------------------------
# STAGE: Upload + validate, save nothing to live data
# ---------------------------------------------------------
@families_bp.route('/api/families/import/stage', methods=['POST'])
@role_required('admin')
def stage_family_import():
    raw_barangay_id = request.form.get('barangay_id', '').strip()
    if not raw_barangay_id:
        return jsonify({'error': 'Please select a barangay before uploading.'}), 400

    target_barangay = _resolve_barangay_by_id(raw_barangay_id)
    if not target_barangay:
        return jsonify({'error': 'Selected barangay was not found.'}), 400

    file_storage = request.files.get('file')
    if not file_storage:
        return jsonify({'error': 'Choose an .xlsx file to import.'}), 400

    filename = str(file_storage.filename or '')
    if filename.casefold().endswith('.xls'):
        return jsonify({'error': 'Please save the file as .xlsx and upload again.'}), 400
    if not filename.casefold().endswith('.xlsx'):
        return jsonify({'error': 'Upload an Excel (.xlsx) file.'}), 400

    file_bytes = file_storage.read()

    if len(file_bytes) == 0:
        return jsonify({'error': 'The uploaded file is empty.'}), 400

    if len(file_bytes) > MAX_FILE_SIZE:
        return jsonify({
            'error': f'File too large. Maximum size is {MAX_FILE_SIZE // (1024 * 1024)} MB.'
        }), 400

    if not file_bytes.startswith(EXCEL_MAGIC):
        return jsonify({
            'error': 'The file does not appear to be a valid Excel (.xlsx) file.'
        }), 400

    try:
        wrapper = _BytesFileWrapper(file_bytes, file_storage.filename or 'import.xlsx')
        preview = _preview_family_workbook(wrapper, target_barangay=target_barangay)
    except Exception as e:
        return jsonify({
            'error': f'The workbook could not be read: {str(e)}'
        }), 400

    _cleanup_staged_imports()
    current_user = str(get_jwt_identity())
    user_tokens = sorted(
        (
            (value.get('expires_at', 0), key)
            for key, value in STAGED_IMPORTS.items()
            if str(value.get('created_by')) == current_user
        ),
        key=lambda item: item[0],
    )
    while len(user_tokens) >= MAX_STAGED_PER_USER:
        _, oldest_token = user_tokens.pop(0)
        _delete_staged_import(oldest_token)

    token = str(uuid.uuid4())
    _save_staged_import(token, {
        'file_bytes': file_bytes,
        'preview': preview,
        'filename': file_storage.filename or 'import.xlsx',
        'barangay_id': target_barangay.id,
        'expires_at': time.time() + STAGING_TTL_SECONDS,
        'created_by': current_user,
    })

    # Send optimized family payload to the frontend for the review UI
    slim_families = [
        {
            'family_code': f['family_code'],
            'head_name': f['head_name'],
            'barangay': f['barangay'],
            'barangay_id': f['barangay_id'],
            'contact_number': f.get('contact_number'),
            'address': f.get('address'),
            'member_count': f['member_count'],
            'status': f.get('status', 'new'),
            'auto_add_head': bool(f.get('auto_add_head')),
            'previous_year_match': f.get('previous_year_match'),
            'db_family_id': f.get('db_family_id'),
            'new_members': [
                {'full_name': m.get('full_name') or f"{m.get('first_name', '')} {m.get('last_name', '')}".strip()}
                for m in f.get('new_members', [])
            ],
            'members_to_fill': [
                {'name': m.get('name', '')}
                for m in f.get('members_to_fill', [])
            ],
            'existing_members': f.get('existing_members', []),
            'members': [
                {'full_name': m.get('full_name') or f"{m.get('first_name', '')} {m.get('last_name', '')}".strip()}
                for m in f.get('members', [])
            ] if f.get('status') == 'new' else [],
        }
        for f in preview['families']
    ]

    return jsonify({
        'staging_token': token,
        'expires_in': STAGING_TTL_SECONDS,
        'filename': file_storage.filename,
        'target_barangay': preview.get('target_barangay'),
        'families': slim_families,
        'errors': preview['errors'],
        'warnings': preview['warnings'],
        'rows': preview['rows'],
        'barangay_rows': preview.get('barangay_rows', preview['rows']),
        'new_households': preview['new_households'],
        'updated_households': preview['updated_households'],
        'skipped_households': preview['skipped_households'],
        'new_members_to_add': preview['new_members_to_add'],
        'members_to_fill': preview['members_to_fill'],
        'previous_year': preview.get('previous_year'),
        'returning_unchanged_households': preview.get('returning_unchanged_households', 0),
        'returning_changed_households': preview.get('returning_changed_households', 0),
        'brand_new_households': preview.get('brand_new_households', 0),
        'other_barangay_rows': preview.get('other_barangay_rows', []),
        'other_barangay_skipped': preview.get('other_barangay_skipped', 0),
        'can_import': preview['can_import'],
    }), 200


# ---------------------------------------------------------
# COMMIT: Require a valid staging token, re-validate, save in one transaction
# ---------------------------------------------------------
@families_bp.route('/api/families/import/commit', methods=['POST'])
@role_required('admin')
def commit_family_import():
    data = request.get_json(silent=True) or {}
    token = data.get('staging_token') or data.get('token')

    if not token:
        return jsonify({
            'error': 'This upload has expired. Please upload the file again.'
        }), 400

    staged = _get_staged_import(token)
    if not staged:
        return jsonify({
            'error': 'This upload has expired. Please upload the file again.'
        }), 400

    if time.time() > staged['expires_at']:
        _delete_staged_import(token)
        return jsonify({
            'error': 'This upload has expired. Please upload the file again.'
        }), 400

    if str(staged.get('created_by')) != str(get_jwt_identity()):
        return jsonify({
            'error': 'This upload has expired. Please upload the file again.'
        }), 400

    staged_barangay_id = staged.get('barangay_id')
    target_barangay = None
    if staged_barangay_id is not None:
        target_barangay = _resolve_barangay_by_id(staged_barangay_id)
        if not target_barangay:
            return jsonify({'error': 'Selected barangay no longer exists.'}), 400

    # Re-validate on the server against the live database state
    try:
        wrapper = _BytesFileWrapper(staged['file_bytes'], staged.get('filename', 'import.xlsx'))
        preview = _preview_family_workbook(wrapper, target_barangay=target_barangay)
    except Exception as e:
        return jsonify({'error': f'Failed to check file before saving: {str(e)}'}), 400

    if preview['errors']:
        return jsonify({'error': 'Errors found in the file. Cannot proceed.'}), 400

    if not preview['can_import']:
        return jsonify({'error': 'Nothing to add. Everyone in this file is already registered.'}), 400

    active_year = get_or_create_active_year()
    if not active_year:
        return jsonify({'error': 'No active roster year found. Please configure an active roster year first.'}), 400

    try:
        counts = _commit_preview_families(preview, active_year, get_jwt_identity())
        created_count = counts['created_count']
        updated_count = counts['updated_count']
        skipped_count = counts['skipped_count']
        residents_created = counts['residents_created']
        members_filled_count = counts['members_filled_count']

        barangay_scope_label = f' for Barangay {target_barangay.name}' if target_barangay else ''
        log_action = (
            f'Imported Excel roster{barangay_scope_label}: {created_count} created, {updated_count} updated '
            f'({residents_created} residents added, {members_filled_count} members with blank fields filled), '
            f'{skipped_count} skipped'
        )[:255]
        db.session.add(SystemLog(
            user_id=_parse_uploader_id(get_jwt_identity()),
            action=log_action,
        ))
        db.session.commit()
    except Exception as e:
        db.session.rollback()
        return jsonify({'error': f'Import failed: {str(e)}'}), 500

    _delete_staged_import(token)
    _cleanup_staged_imports()

    return jsonify({
        'message': f'Import completed{barangay_scope_label}: {created_count} created, {updated_count} updated, {skipped_count} skipped.',
        'barangay': preview.get('target_barangay'),
        'families_created': created_count,
        'families_updated': updated_count,
        'families_skipped': skipped_count,
        'residents_created': residents_created,
        'members_filled': members_filled_count,
        'other_barangay_rows_skipped': preview.get('other_barangay_skipped', 0),
        'failed_rows': 0,
    }), 201


def _serialize_family_detail(family):
    residents = (
        Resident.query.filter_by(family_id=family.id)
        .order_by(Resident.is_head_of_family.desc(), Resident.id.asc())
        .all()
    )
    if residents and (not any(r.is_head_of_family for r in residents) or family.member_count != len(residents)):
        residents = _sync_household_and_barangay(family)
        db.session.commit()
    result = _family_list_rows([family])[0]
    resident_ids = [r.id for r in residents]
    evacuation_by_resident = {}
    if resident_ids:
        rows = (
            db.session.query(EvacuationAssignment, EvacuationCenterRoom, EvacuationCenter)
            .join(EvacuationCenterRoom, EvacuationCenterRoom.id == EvacuationAssignment.room_id)
            .join(EvacuationCenter, EvacuationCenter.id == EvacuationCenterRoom.evacuation_center_id)
            .filter(EvacuationAssignment.resident_id.in_(resident_ids))
            .order_by(EvacuationAssignment.id.asc())
            .all()
        )
        for assignment, room, center in rows:
            if assignment.resident_id not in evacuation_by_resident:
                evacuation_by_resident[assignment.resident_id] = {
                    'assignment_id': assignment.id,
                    'room_id': room.id,
                    'room_number': room.room_number,
                    'floor': room.floor,
                    'center_id': center.id,
                    'center_name': center.name,
                    'assigned_at': to_utc_iso(assignment.assigned_at),
                    'checked_in_at': to_utc_iso(assignment.checked_in_at),
                    'is_checked_in': assignment.checked_in_at is not None,
                }
    members_list = []
    for member in residents:
        m_dict = member.to_dict()
        m_dict['evacuation'] = evacuation_by_resident.get(member.id)
        members_list.append(m_dict)
    result['members'] = members_list
    if result.get('current_room_id'):
        room_assigned = EvacuationAssignment.query.filter_by(room_id=result['current_room_id']).count()
        room_occ = EvacuationAssignment.query.filter(
            EvacuationAssignment.room_id == result['current_room_id'],
            EvacuationAssignment.checked_in_at.isnot(None)
        ).count()
        result['current_room_occupied'] = room_occ
        result['current_room_assigned'] = room_assigned
        result['current_room_available'] = max((result.get('current_room_capacity') or 0) - room_occ, 0)
        result['current_room_unassigned'] = max((result.get('current_room_capacity') or 0) - room_assigned, 0)
    return result


@families_bp.route('/api/families/<int:family_id>', methods=['GET'])
@role_required('admin', 'lgu_personnel')
def get_family(family_id):
    family = db.session.get(Family, family_id)
    if not family:
        return jsonify({'error': 'Family not found'}), 404
    return jsonify(_serialize_family_detail(family))


def _family_duplicate(barangay_id, family_code, head_name):
    active_year = get_or_create_active_year()
    if not active_year:
        return None
    if family_code:
        existing_code = Family.query.filter_by(
            roster_year_id=active_year.id,
            family_code=family_code
        ).first()
        if existing_code:
            return f"Family code '{family_code}' already exists for this roster year."
    if head_name and barangay_id:
        existing_head = Family.query.filter(
            Family.roster_year_id == active_year.id,
            Family.barangay_id == barangay_id,
            func.lower(Family.head_name) == func.lower(head_name)
        ).first()
        if existing_head:
            return f"Family with head '{head_name}' already exists in this barangay for this roster year."
    return None


@families_bp.route('/api/families', methods=['POST'])
@role_required('admin', 'lgu_personnel')
def add_family():
    data = request.get_json(silent=True) or {}
    try:
        barangay_id = int(data.get('barangay_id'))
    except (TypeError, ValueError):
        return jsonify({'error': 'Barangay is required'}), 400

    barangay = db.session.get(Barangay, barangay_id)
    if not barangay:
        return jsonify({'error': 'Barangay not found'}), 404

    head_name = re.sub(r'\s+', ' ', str(data.get('head_name') or '').strip())
    members = data.get('members') or []
    if not isinstance(members, list) or len(members) > 100:
        return jsonify({'error': 'Members must be a list of no more than 100 people'}), 400

    if not head_name and members:
        head_candidate = next((m for m in members if isinstance(m, dict) and m.get('is_head_of_family')), members[0] if isinstance(members[0], dict) else None)
        if head_candidate:
            fn, mn, ln, sf = _member_name(head_candidate)
            head_name = ' '.join(part for part in (fn, mn, ln, sf) if part)

    if not head_name or len(head_name) > 150:
        return jsonify({'error': 'Head of family is required and must be 150 characters or fewer'}), 400

    family_code = re.sub(r'\s+', ' ', str(data.get('family_code') or '').strip())
    if not family_code:
        family_code = f'FAM-{barangay_id}-{uuid.uuid4().hex[:8].upper()}'
    if len(family_code) > 100:
        return jsonify({'error': 'Family code must be 100 characters or fewer'}), 400

    contact_number = str(data.get('contact_number') or '').strip() or None
    address = str(data.get('address') or '').strip() or None
    if contact_number and len(contact_number) > 20:
        return jsonify({'error': 'Contact number must be 20 characters or fewer'}), 400
    if address and len(address) > 255:
        return jsonify({'error': 'Address must be 255 characters or fewer'}), 400

    parsed_members = []
    member_keys = set()
    head_data = None
    for index, member in enumerate(members, start=1):
        if not isinstance(member, dict):
            return jsonify({'error': f'Member {index} must be an object'}), 400
        first_name, middle_name, last_name, suffix = _member_name(member)
        if not first_name or not last_name:
            return jsonify({'error': f'Member {index} needs first and last names'}), 400
        if any(len(part) > 100 for part in (first_name, middle_name, last_name) if part):
            return jsonify({'error': f'Member {index} has a name field longer than 100 characters'}), 400
        if suffix and len(suffix) > 20:
            return jsonify({'error': f'Member {index} suffix must be 20 characters or fewer'}), 400
        name = ' '.join(part for part in (first_name, middle_name, last_name, suffix) if part)
        member_contact = str(member.get('contact_number') or '').strip()
        if len(member_contact) > 20:
            return jsonify({'error': f'Member {index} contact number must be 20 characters or fewer'}), 400
        normalized_name = _normalize_text(name)
        if normalized_name in member_keys:
            return jsonify({'error': f'Duplicate member name: {name}'}), 400
        member_keys.add(normalized_name)

        try:
            dob = date.fromisoformat(str(member.get('date_of_birth'))) if member.get('date_of_birth') else None
            flags = {
                field: _parse_optional_bool(member.get(field), field.replace('_', ' '))
                for field in (
                    'is_head_of_family', 'is_pwd', 'is_pregnant',
                    'is_lactating', 'is_solo_parent', 'needs_assistance',
                )
            }
        except (TypeError, ValueError) as error:
            return jsonify({'error': f'Member {index}: {error}'}), 400
        if dob and dob >= philippines_now().date():
            return jsonify({'error': f'Member {index} date of birth must be a past date'}), 400
        if dob and dob.year < 1900:
            return jsonify({'error': f'Member {index} date of birth must be in or after 1900'}), 400

        member_data = {
            'first_name': first_name,
            'middle_name': middle_name,
            'last_name': last_name,
            'suffix': suffix,
            'date_of_birth': dob,
            'gender': _normalize_gender(member.get('gender')),
            'relationship_to_head': str(member.get('relationship_to_head') or '').strip() or None,
            'contact_number': member_contact or None,
            'disability_type': str(member.get('disability_type') or '').strip() or None,
            'disability_notes': str(member.get('disability_notes') or '').strip() or None,
            'medical_notes': str(member.get('medical_notes') or '').strip() or None,
            'notes': str(member.get('notes') or '').strip() or None,
            'vulnerable_members': str(member.get('vulnerable_members') or '').strip() or None,
            **flags,
        }
        if member_data['gender'] and len(member_data['gender']) > 20:
            return jsonify({'error': f'Member {index} gender must be 20 characters or fewer'}), 400
        if member_data['relationship_to_head'] and len(member_data['relationship_to_head']) > 50:
            return jsonify({'error': f'Member {index} relationship must be 50 characters or fewer'}), 400
        if member_data['disability_type'] and len(member_data['disability_type']) > 100:
            return jsonify({'error': f'Member {index} disability type must be 100 characters or fewer'}), 400
        if member_data['vulnerable_members'] and len(member_data['vulnerable_members']) > 255:
            return jsonify({'error': f'Member {index} vulnerability details must be 255 characters or fewer'}), 400
        if member_data['contact_number'] and len(member_data['contact_number']) > 20:
            return jsonify({'error': f'Member {index} contact number must be 20 characters or fewer'}), 400

        if member_data['is_head_of_family'] or normalized_name == _normalize_text(head_name):
            if head_data is not None:
                return jsonify({'error': 'Only one family member can be marked as the household head'}), 400
            member_data['is_head_of_family'] = True
            if not member_data['relationship_to_head'] or _normalize_text(member_data['relationship_to_head']) == 'self':
                member_data['relationship_to_head'] = 'Household Head'
            head_data = member_data
        else:
            parsed_members.append(member_data)

    if head_data is None:
        head_name_parts = _split_full_name(head_name)
        head_data = {
            'first_name': head_name_parts[0],
            'middle_name': head_name_parts[1],
            'last_name': head_name_parts[2],
            'suffix': None,
            'date_of_birth': None,
            'gender': None,
            'relationship_to_head': 'Household Head',
            'contact_number': contact_number,
            'disability_type': None,
            'disability_notes': None,
            'medical_notes': None,
            'notes': None,
            'vulnerable_members': None,
            'is_head_of_family': True,
            'is_pwd': False,
            'is_pregnant': False,
            'is_lactating': False,
            'is_solo_parent': False,
            'needs_assistance': False,
        }
    else:
        computed_head_name = ' '.join(part for part in (
            head_data['first_name'], head_data['middle_name'],
            head_data['last_name'], head_data['suffix']
        ) if part)
        if _normalize_text(computed_head_name) != _normalize_text(head_name):
            return jsonify({'error': 'Household head details must match the household head name'}), 400
        head_name = computed_head_name

    assignment = data.get('assignment')
    assignment_room = None
    assignment_center = None
    if assignment:
        if not isinstance(assignment, dict):
            return jsonify({'error': 'Assignment must include a center'}), 400
        try:
            assignment_center = db.session.get(EvacuationCenter, int(assignment.get('center_id')))
        except (TypeError, ValueError):
            assignment_center = None
        if not assignment_center:
            return jsonify({'error': 'Selected evacuation center was not found'}), 404
        if not assignment_center.is_active:
            return jsonify({'error': 'Cannot assign a family to an inactive center'}), 400
        if assignment_center.geom is None:
            return jsonify({'error': 'Cannot assign a family to an evacuation center that is not mapped yet. Place the center on the map first.'}), 400

        raw_room_id = assignment.get('room_id')
        assign_structure_mode = getattr(assignment_center, 'structure_mode', None) or 'buildings_and_rooms'
        if raw_room_id not in (None, ''):
            if assign_structure_mode == 'open_area':
                return jsonify({'error': 'Open area centers do not use rooms; assign directly to the center'}), 400
            try:
                assignment_room = (
                    EvacuationCenterRoom.query
                    .filter_by(id=int(raw_room_id))
                    .with_for_update()
                    .first()
                )
            except (TypeError, ValueError):
                assignment_room = None
            if not assignment_room or not assignment_room.is_active:
                return jsonify({'error': 'Cannot assign a family to an inactive or missing room'}), 400
            if assignment_room.evacuation_center_id != assignment_center.id:
                return jsonify({'error': 'Selected room does not belong to the selected center'}), 400
            if assign_structure_mode == 'buildings_and_rooms':
                if not assignment_room.building:
                    return jsonify({'error': 'Cannot assign a family to a room that is not linked to a building.'}), 400
                if assignment_room.building.status != 'open':
                    return jsonify({'error': f"Cannot assign a family to a room in a building with status '{assignment_room.building.status}'. Only 'open' buildings can receive new assignments."}), 400
                if assignment_room.building.geom is None:
                    return jsonify({'error': f"Cannot assign a family to a room in '{assignment_room.building.name or 'this building'}' because the building is not mapped yet. Place the building on the map first."}), 400
            room_usage = assignment_room.capacity_usage()
            needed_spaces = len(parsed_members) + 1
            if room_usage['available_slots'] < 1:
                db.session.rollback()
                return jsonify({'error': f"Room has no family slots available ({assignment_room.family_slots} total, {room_usage['used_slots']} used).", 'limit': 'family_slots'}), 400
            if room_usage['available_spaces'] < needed_spaces:
                db.session.rollback()
                return jsonify({'error': f"Room has only {room_usage['available_spaces']} people space(s) available; this household needs {needed_spaces}.", 'limit': 'people_spaces'}), 400
        else:
            if assign_structure_mode != 'open_area':
                return jsonify({'error': 'Selected evacuation center requires a room assignment'}), 400
            active_ry_id = get_active_roster_year_id()
            center_assigned_q = (
                db.session.query(func.count(EvacuationAssignment.id))
                .select_from(EvacuationAssignment)
                .outerjoin(Resident, EvacuationAssignment.resident_id == Resident.id)
                .outerjoin(Family, Resident.family_id == Family.id)
                .outerjoin(EvacuationCenterRoom, EvacuationAssignment.room_id == EvacuationCenterRoom.id)
                .filter(or_(
                    EvacuationAssignment.evacuation_center_id == assignment_center.id,
                    EvacuationCenterRoom.evacuation_center_id == assignment_center.id
                ))
            )
            if active_ry_id is not None:
                center_assigned_q = center_assigned_q.filter(active_assignment_year_filter(active_ry_id))
            current_center_assigned = center_assigned_q.scalar() or 0
            effective_cap = assignment_center.capacity or 0
            if effective_cap <= 0 or current_center_assigned + len(parsed_members) + 1 > effective_cap:
                return jsonify({
                    'error': f'Center does not have enough capacity. Available: {max(effective_cap - current_center_assigned, 0)}, Needed: {len(parsed_members) + 1}'
                }), 400

    duplicate_error = _family_duplicate(barangay_id, family_code, head_name)
    if duplicate_error:
        return jsonify({'error': duplicate_error}), 409

    active_year = get_or_create_active_year()
    if not active_year:
        return jsonify({'error': 'No active roster year found. Please configure an active roster year first.'}), 400

    member_count = len(parsed_members) + 1
    family = Family(
        roster_year_id=active_year.id,
        barangay_id=barangay_id,
        family_code=family_code,
        head_name=head_name,
        member_count=member_count,
        contact_number=contact_number or head_data.get('contact_number'),
        address=address,
        remarks=str(data.get('remarks') or head_data.get('remarks') or '').strip() or None,
        uploaded_by=get_jwt_identity(),
        evacuation_status='Assigned' if assignment_center else 'Unassigned',
    )

    try:
        db.session.add(family)
        db.session.flush()
        resident_data = [head_data, *parsed_members]
        residents = []
        for member_data in resident_data:
            resident = Resident(
                family_id=family.id,
                first_name=member_data['first_name'],
                middle_name=member_data['middle_name'],
                last_name=member_data['last_name'],
                suffix=member_data['suffix'],
                date_of_birth=member_data['date_of_birth'],
                gender=member_data['gender'],
                relationship_to_head=member_data['relationship_to_head'],
                is_head_of_family=member_data['is_head_of_family'],
                is_pwd=member_data['is_pwd'],
                disability_type=member_data['disability_type'],
                disability_notes=member_data['disability_notes'],
                is_pregnant=member_data['is_pregnant'],
                is_lactating=member_data['is_lactating'],
                is_solo_parent=member_data['is_solo_parent'],
                needs_assistance=member_data['needs_assistance'],
                medical_notes=member_data['medical_notes'],
                notes=member_data['notes'],
                alternate_contact=(
                    str(data.get('alternate_contact') or member_data.get('alternate_contact') or '').strip() or None
                    if member_data['is_head_of_family'] else None
                ),
            )
            db.session.add(resident)
            residents.append(resident)
        if assignment_center:
            db.session.flush()
            db.session.add_all(
                EvacuationAssignment(
                    resident_id=resident.id,
                    room_id=assignment_room.id if assignment_room else None,
                    evacuation_center_id=assignment_center.id,
                )
                for resident in residents
            )
        db.session.flush()
        _sync_household_and_barangay(family)
        db.session.add(SystemLog(
            user_id=get_jwt_identity(),
            action=f'Added family {family.family_code} in {barangay.name}',
        ))
        db.session.commit()
    except IntegrityError:
        db.session.rollback()
        return jsonify({'error': 'A duplicate family record was detected; review the list and try again.'}), 409

    return jsonify({
        'message': 'Family added successfully',
        'family': _serialize_family_detail(family),
    }), 201


def _normalize_gender(raw):
    val = str(raw or '').strip()
    if not val or val.lower() in {'not specified', 'select gender'}:
        return None
    if val.lower() == 'male':
        return 'Male'
    if val.lower() == 'female':
        return 'Female'
    return val


def _parse_member_payload(data, default_is_head=False):
    first_name = str(data.get('first_name') or '').strip()
    middle_name = str(data.get('middle_name') or '').strip() or None
    last_name = str(data.get('last_name') or '').strip()
    suffix = str(data.get('suffix') or '').strip() or None

    if not first_name and not last_name:
        fallback_name = data.get('full_name') or data.get('household_head_name')
        parsed = _split_full_name(fallback_name)
        if parsed:
            first_name, middle_name, last_name = parsed

    if not first_name or not last_name:
        raise ValueError('First name and last name are required')
    if any(len(part) > 100 for part in (first_name, middle_name, last_name) if part):
        raise ValueError('Name fields must be 100 characters or fewer')
    if suffix and len(suffix) > 20:
        raise ValueError('Suffix must be 20 characters or fewer')

    raw_dob = data.get('date_of_birth')
    dob = None
    if raw_dob:
        try:
            dob = date.fromisoformat(str(raw_dob))
        except (TypeError, ValueError):
            raise ValueError('Date of birth must be a valid YYYY-MM-DD date')
        if dob >= philippines_now().date():
            raise ValueError('Date of birth must be a past date')
        if dob.year < 1900:
            raise ValueError('Date of birth must be in or after 1900')

    flags = {}
    for field in (
        'is_head_of_family', 'is_pwd', 'is_pregnant',
        'is_lactating', 'is_solo_parent', 'needs_assistance',
    ):
        if field in data:
            flags[field] = _parse_optional_bool(data.get(field), field.replace('_', ' '))
        elif field == 'is_head_of_family':
            flags[field] = default_is_head
        else:
            flags[field] = False

    contact_number = str(data.get('contact_number') or '').strip() or None
    if contact_number and len(contact_number) > 20:
        raise ValueError('Contact number must be 20 characters or fewer')

    alternate_contact = str(data.get('alternate_contact') or '').strip() or None
    if alternate_contact and len(alternate_contact) > 50:
        raise ValueError('Alternate contact must be 50 characters or fewer')

    gender = _normalize_gender(data.get('gender'))
    if gender and len(gender) > 20:
        raise ValueError('Gender must be 20 characters or fewer')

    relationship_to_head = str(data.get('relationship_to_head') or '').strip() or None
    if relationship_to_head and len(relationship_to_head) > 50:
        raise ValueError('Relationship must be 50 characters or fewer')

    disability_type = str(data.get('disability_type') or '').strip() or None
    if disability_type and len(disability_type) > 100:
        raise ValueError('Disability type must be 100 characters or fewer')

    vulnerable_members = str(data.get('vulnerable_members') or '').strip() or None
    if vulnerable_members and len(vulnerable_members) > 255:
        raise ValueError('Vulnerability summary must be 255 characters or fewer')

    return {
        'first_name': first_name,
        'middle_name': middle_name,
        'last_name': last_name,
        'suffix': suffix,
        'date_of_birth': dob,
        'gender': gender,
        'relationship_to_head': relationship_to_head,
        'contact_number': contact_number,
        'alternate_contact': alternate_contact,
        'disability_type': disability_type,
        'disability_notes': str(data.get('disability_notes') or '').strip() or None,
        'medical_notes': str(data.get('medical_notes') or '').strip() or None,
        'notes': str(data.get('notes') or '').strip() or None,
        'remarks': str(data.get('remarks') or '').strip() or None,
        'vulnerable_members': vulnerable_members,
        **flags,
    }


# =========================================================
# ADD FAMILY MEMBER
# =========================================================
@families_bp.route(
    '/api/families/<int:family_id>/members',
    methods=['POST']
)
@jwt_required()
@role_required('admin', 'lgu_personnel')
def add_family_member(family_id):
    family = db.session.get(Family, family_id)
    if not family:
        return jsonify({"error": "Family not found"}), 404

    data = request.get_json(silent=True)
    if not data:
        return jsonify({"error": "No data provided"}), 400

    try:
        parsed = _parse_member_payload(data, default_is_head=False)
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    existing_members = Resident.query.filter_by(family_id=family.id).all()
    new_full_name = ' '.join(part for part in (
        parsed['first_name'], parsed['middle_name'], parsed['last_name'], parsed['suffix']
    ) if part)
    if any(_normalize_text(m.get_full_name()) == _normalize_text(new_full_name) for m in existing_members):
        return jsonify({"error": f"A family member named '{new_full_name}' already exists in this household."}), 409

    has_head = any(m.is_head_of_family for m in existing_members)
    promote_to_head = bool(parsed['is_head_of_family'])
    is_head = promote_to_head or not has_head

    shared_address = (
        str(data.get("address") or "").strip()
        or next((m.address for m in existing_members if m.address), None)
    )
    barangay_name = family.barangay.name if family.barangay else str(data.get("barangay") or "")

    # Check if family currently has an active room assignment
    existing_assignment = (
        db.session.query(EvacuationAssignment)
        .join(Resident, EvacuationAssignment.resident_id == Resident.id)
        .filter(Resident.family_id == family.id)
        .first()
    )
    assigned_room = None
    if existing_assignment:
        assigned_room = (
            EvacuationCenterRoom.query
            .filter_by(id=existing_assignment.room_id)
            .with_for_update()
            .first()
        )
        if assigned_room:
            usage = assigned_room.capacity_usage()
            if usage['available_spaces'] < 1:
                db.session.rollback()
                return jsonify({
                    "error": f"Cannot add a member: Room {assigned_room.room_number} has no people spaces available ({assigned_room.people_spaces} total, {usage['used_spaces']} used). Move the family to a room with space first.",
                    "limit": "people_spaces",
                }), 400

    if is_head and has_head:
        for m in existing_members:
            if m.is_head_of_family:
                m.is_head_of_family = False
                if _normalize_text(m.relationship_to_head) in {'self', 'household head', ''}:
                    m.relationship_to_head = str(data.get('previous_head_relationship') or 'Family Member')

    new_count = len(existing_members) + 1
    if shared_address and not family.address:
        family.address = shared_address
    resident = Resident(
        family_id=family.id,
        first_name=parsed['first_name'],
        middle_name=parsed['middle_name'],
        last_name=parsed['last_name'],
        suffix=parsed['suffix'],
        alternate_contact=parsed['alternate_contact'],
        date_of_birth=parsed['date_of_birth'],
        gender=parsed['gender'],
        relationship_to_head='Household Head' if is_head else parsed['relationship_to_head'],
        is_head_of_family=is_head,
        is_pwd=parsed['is_pwd'],
        disability_type=parsed['disability_type'],
        disability_notes=parsed['disability_notes'],
        is_pregnant=parsed['is_pregnant'],
        is_lactating=parsed['is_lactating'],
        is_solo_parent=parsed['is_solo_parent'],
        needs_assistance=parsed['needs_assistance'],
        medical_notes=parsed['medical_notes'],
        notes=parsed['notes'],
    )

    db.session.add(resident)
    db.session.flush()

    if assigned_room:
        db.session.add(EvacuationAssignment(
            resident_id=resident.id,
            evacuation_center_id=assigned_room.evacuation_center_id,
            room_id=assigned_room.id
        ))
        db.session.flush()
    elif existing_assignment and existing_assignment.evacuation_center_id:
        db.session.add(EvacuationAssignment(
            resident_id=resident.id,
            evacuation_center_id=existing_assignment.evacuation_center_id,
            room_id=None
        ))
        db.session.flush()

    _sync_household_and_barangay(family)

    db.session.add(SystemLog(
        user_id=get_jwt_identity(),
        action=f"Added member '{resident.get_full_name()}' to family {family.family_code}"
    ))
    db.session.commit()

    return jsonify({
        "message": "Family member added successfully",
        "member": resident.to_dict(),
        "family": _serialize_family_detail(family),
    }), 201


# =========================================================
# UPDATE FAMILY MEMBER
# =========================================================
@families_bp.route(
    '/api/families/<int:family_id>/members/<int:member_id>',
    methods=['PUT']
)
@jwt_required()
@role_required('admin', 'lgu_personnel')
def update_family_member(family_id, member_id):
    family = db.session.get(Family, family_id)
    if not family:
        return jsonify({"error": "Family not found"}), 404

    resident = Resident.query.filter_by(id=member_id, family_id=family.id).first()
    if not resident:
        return jsonify({"error": "Family member not found"}), 404

    data = request.get_json(silent=True) or {}
    try:
        parsed = _parse_member_payload(data, default_is_head=resident.is_head_of_family)
    except ValueError as err:
        return jsonify({"error": str(err)}), 400

    other_members = Resident.query.filter(
        Resident.family_id == family.id,
        Resident.id != resident.id
    ).all()
    updated_full_name = ' '.join(part for part in (
        parsed['first_name'], parsed['middle_name'], parsed['last_name'], parsed['suffix']
    ) if part)
    if any(_normalize_text(m.get_full_name()) == _normalize_text(updated_full_name) for m in other_members):
        return jsonify({"error": f"Another member in this household already has the name '{updated_full_name}'."}), 409

    # Handle household head promotion / demotion rules
    wants_to_be_head = bool(parsed['is_head_of_family'])
    if resident.is_head_of_family and not wants_to_be_head:
        if not any(m.is_head_of_family for m in other_members):
            return jsonify({
                "error": "Every household must have a designated household head. Select another member as the household head instead."
            }), 400

    if wants_to_be_head and not resident.is_head_of_family:
        prev_rel = str(data.get('previous_head_relationship') or 'Family Member').strip() or 'Family Member'
        for m in other_members:
            if m.is_head_of_family:
                m.is_head_of_family = False
                if _normalize_text(m.relationship_to_head) in {'self', 'household head', ''}:
                    m.relationship_to_head = prev_rel
        resident.is_head_of_family = True

    resident.first_name = parsed['first_name']
    resident.middle_name = parsed['middle_name']
    resident.last_name = parsed['last_name']
    resident.suffix = parsed['suffix']
    resident.date_of_birth = parsed['date_of_birth']
    if 'gender' in data:
        resident.gender = parsed['gender']
    resident.relationship_to_head = (
        'Household Head'
        if resident.is_head_of_family
        else parsed['relationship_to_head']
    )
    if 'contact_number' in data:
        resident.contact_number = parsed['contact_number']
        if resident.is_head_of_family:
            family.contact_number = parsed['contact_number']
    if 'alternate_contact' in data:
        resident.alternate_contact = parsed['alternate_contact']
    resident.is_pwd = parsed['is_pwd']
    resident.disability_type = parsed['disability_type'] if parsed['is_pwd'] else None
    resident.disability_notes = parsed['disability_notes'] if parsed['is_pwd'] else None
    resident.is_pregnant = (
        parsed['is_pregnant'] if resident.gender == 'Female' else False
    )
    resident.is_lactating = (
        parsed['is_lactating'] if resident.gender == 'Female' else False
    )
    resident.is_solo_parent = parsed['is_solo_parent']
    if 'needs_assistance' in data:
        resident.needs_assistance = parsed['needs_assistance']
    resident.medical_notes = parsed['medical_notes']
    resident.notes = parsed['notes']
    # Vulnerability and remarks now belong to the family level

    db.session.flush()
    _sync_household_and_barangay(family)

    db.session.add(SystemLog(
        user_id=get_jwt_identity(),
        action=f"Updated member '{resident.get_full_name()}' in family {family.family_code}"
    ))
    db.session.commit()

    return jsonify({
        "message": "Member details updated successfully.",
        "member": resident.to_dict(),
        "family": _serialize_family_detail(family),
    }), 200


# =========================================================
# DELETE FAMILY MEMBER
# =========================================================



@families_bp.route(
    '/api/families/<int:family_id>/members/<int:member_id>',
    methods=['DELETE']
)
@jwt_required()
@role_required('admin', 'lgu_personnel')
def delete_family_member(family_id, member_id):
    family = db.session.get(Family, family_id)
    if not family:
        return jsonify({"error": "Family not found"}), 404

    resident = Resident.query.filter_by(id=member_id, family_id=family.id).first()
    if not resident:
        return jsonify({"error": "Family member not found"}), 404

    total_members = Resident.query.filter_by(family_id=family.id).count()
    if total_members <= 1:
        return jsonify({
            "error": "A household must have at least one member. Delete the household record if you want to remove the entire household."
        }), 400

    if resident.is_head_of_family:
        body = request.get_json(silent=True) or {}
        replacement_head_id = request.args.get('replacement_head_id') or body.get('replacement_head_id')
        if not replacement_head_id:
            return jsonify({
                "error": "Cannot remove the household head while other members remain. Designate another member as the household head first."
            }), 400
        try:
            replacement = Resident.query.filter_by(
                id=int(replacement_head_id),
                family_id=family.id
            ).first()
        except (TypeError, ValueError):
            replacement = None
        if not replacement or replacement.id == resident.id:
            return jsonify({
                "error": "Valid replacement household head from the same household is required."
            }), 400
        replacement.is_head_of_family = True
        replacement.relationship_to_head = 'Household Head'
        resident.is_head_of_family = False

    member_name = resident.get_full_name()
    EvacuationAssignment.query.filter_by(resident_id=resident.id).delete()
    db.session.delete(resident)
    db.session.flush()

    _sync_household_and_barangay(family)

    db.session.add(SystemLog(
        user_id=get_jwt_identity(),
        action=f"Removed member '{member_name}' from family {family.family_code}"
    ))
    db.session.commit()

    return jsonify({
        "message": f"Removed '{member_name}' from the household.",
        "family": _serialize_family_detail(family),
    }), 200


# =========================================================
# GET FAMILY MEMBERS
# =========================================================
@families_bp.route(
    '/api/families/<int:family_id>/members',
    methods=['GET']
)
@jwt_required()
@role_required('admin', 'lgu_personnel')
def get_family_members(family_id):

    family = db.session.get(Family, family_id)

    if not family:
        return jsonify({
            "error": "Family not found"
        }), 404

    members = Resident.query.filter_by(
        family_id=family_id
    ).order_by(
        Resident.is_head_of_family.desc(),
        Resident.id.asc()
    ).all()

    return jsonify([
        member.to_dict()
        for member in members
    ]), 200


# =========================================================
# ASSIGN FAMILY TO EVACUATION CENTER ROOM
# =========================================================
@families_bp.route('/api/families/<int:family_id>/assign', methods=['POST'])
@role_required('admin', 'lgu_personnel')
def assign_family(family_id):
    family = Family.query.get_or_404(family_id)
    data = request.get_json() or {}

    center_id = data.get('center_id')
    room_id = data.get('room_id')

    if not center_id:
        return jsonify({"error": "Center ID is required"}), 400

    center = EvacuationCenter.query.get(center_id)
    if not center:
        return jsonify({"error": "Evacuation center not found"}), 404
    if not center.is_active:
        return jsonify({"error": "Cannot assign to an inactive evacuation center"}), 400
    if center.geom is None:
        return jsonify({"error": "Cannot assign to an evacuation center that is not mapped yet. Place the center on the map first."}), 400

    # Enforce structure_mode rules for room_id
    structure_mode = getattr(center, 'structure_mode', None) or 'buildings_and_rooms'
    is_direct_venue = (structure_mode == 'open_area')
    if is_direct_venue and room_id:
        return jsonify({"error": "Open area centers do not use rooms; assign directly to the center"}), 400
    if not is_direct_venue and not room_id:
        return jsonify({"error": f"Room ID is required for {center.center_type_name or 'room-based'} centers"}), 400

    room = None
    if room_id:
        room = (
            EvacuationCenterRoom.query
            .filter_by(id=room_id)
            .with_for_update()
            .first()
        )
        if not room:
            return jsonify({"error": "Room not found"}), 404
        if not room.is_active:
            return jsonify({"error": "Cannot assign to an inactive room"}), 400
        if room.evacuation_center_id != center.id:
            return jsonify({"error": "Room does not belong to the selected evacuation center"}), 400

        # Check building status and mapping for buildings_and_rooms structure
        if structure_mode == 'buildings_and_rooms':
            if not room.building:
                return jsonify({"error": "Cannot assign to a room that is not linked to a building."}), 400
            if room.building.status != 'open':
                return jsonify({"error": f"Cannot assign to a room in a building with status '{room.building.status}'. Only 'open' buildings can receive new assignments."}), 400
            if room.building.geom is None:
                return jsonify({"error": f"Cannot assign to a room in '{room.building.name or 'this building'}' because the building is not mapped yet. Place the building on the map first."}), 400

    # A family must not have multiple active assignments
    existing_assignment = (
        db.session.query(EvacuationAssignment)
        .join(Resident, EvacuationAssignment.resident_id == Resident.id)
        .filter(Resident.family_id == family.id)
        .first()
    )
    if existing_assignment:
        return jsonify({"error": "Family already has an active assignment. Use the move option to change rooms or shelters."}), 400

    residents = _sync_household_and_barangay(family)
    needed_spaces = len(residents)

    if room:
        room_usage = room.capacity_usage()
        if room_usage['available_slots'] < 1:
            db.session.rollback()
            return jsonify({
                "error": f"Room has no family slots available ({room.family_slots} total, {room_usage['used_slots']} used).",
                "limit": "family_slots",
                "available_slots": room_usage['available_slots'],
                "needed_slots": 1,
            }), 400
        if room_usage['available_spaces'] < needed_spaces:
            db.session.rollback()
            return jsonify({
                "error": f"Room has only {room_usage['available_spaces']} people space(s) available; this household needs {needed_spaces}.",
                "limit": "people_spaces",
                "available_spaces": room_usage['available_spaces'],
                "needed_spaces": needed_spaces,
            }), 400
    else:
        # Direct center assignment (open_area)
        active_ry_id = get_active_roster_year_id()
        center_assigned_q = (
            db.session.query(func.count(EvacuationAssignment.id))
            .select_from(EvacuationAssignment)
            .outerjoin(Resident, EvacuationAssignment.resident_id == Resident.id)
            .outerjoin(Family, Resident.family_id == Family.id)
            .outerjoin(EvacuationCenterRoom, EvacuationAssignment.room_id == EvacuationCenterRoom.id)
            .filter(or_(
                EvacuationAssignment.evacuation_center_id == center.id,
                EvacuationCenterRoom.evacuation_center_id == center.id
            ))
        )
        if active_ry_id is not None:
            center_assigned_q = center_assigned_q.filter(active_assignment_year_filter(active_ry_id))
        current_center_assigned = center_assigned_q.scalar() or 0
        effective_cap = center.capacity or 0
        if effective_cap <= 0 or current_center_assigned + needed_spaces > effective_cap:
            remaining = max(effective_cap - current_center_assigned, 0)
            return jsonify({
                "error": f"Center does not have enough capacity. Available: {remaining}, Needed: {needed_spaces}",
                "capacity": effective_cap,
                "occupied": current_center_assigned,
                "available": remaining,
                "needed": needed_spaces
            }), 400

    for resident in residents:
        db.session.add(EvacuationAssignment(
            resident_id=resident.id,
            room_id=room.id if room else None,
            evacuation_center_id=center.id
        ))

    family.evacuation_status = "Assigned"
    user_id = get_jwt_identity()
    target_desc = f"{center.name} - Room {room.room_number}" + (f" (floor {room.floor})" if room and room.floor is not None else "") if room else center.name
    db.session.add(SystemLog(
        user_id=user_id,
        action=f"Assigned family '{family.head_name}' ({family.family_code}) to {target_desc}"
    ))
    db.session.commit()

    return jsonify({
        "message": f"Family '{family.head_name}' successfully assigned to {target_desc}.",
        "family_id": family.id,
        "center_id": center.id,
        "center_name": center.name,
        "room_id": room.id if room else None,
        "room_number": room.room_number if room else None,
        "floor": room.floor if room else None,
        "is_assigned": True,
        "assignment_status": "Assigned"
    }), 200


# =========================================================
# MOVE FAMILY TO ANOTHER ROOM / CENTER
# =========================================================
@families_bp.route('/api/families/<int:family_id>/move', methods=['POST'])
@role_required('admin', 'lgu_personnel')
def move_family(family_id):
    family = Family.query.get_or_404(family_id)
    data = request.get_json() or {}

    new_room_id = data.get('room_id')
    new_center_id = data.get('center_id')

    if not new_room_id and not new_center_id:
        return jsonify({"error": "Target center or room ID is required"}), 400

    target_center = None
    new_room = None

    if new_room_id:
        new_room = (
            EvacuationCenterRoom.query
            .filter_by(id=new_room_id)
            .with_for_update()
            .first()
        )
        if not new_room:
            return jsonify({"error": "Target room not found"}), 404
        if not new_room.is_active:
            return jsonify({"error": "Cannot move to an inactive room"}), 400

        target_center = EvacuationCenter.query.get(new_room.evacuation_center_id)
        if not target_center or not target_center.is_active:
            return jsonify({"error": "Target evacuation center is inactive or not found"}), 400

        if new_center_id and int(new_center_id) != target_center.id:
            return jsonify({"error": "Target room does not belong to the selected evacuation center"}), 400
    else:
        target_center = EvacuationCenter.query.get(new_center_id)
        if not target_center or not target_center.is_active:
            return jsonify({"error": "Target evacuation center is inactive or not found"}), 400

    if target_center.geom is None:
        return jsonify({"error": "Cannot move to an evacuation center that is not mapped yet. Place the center on the map first."}), 400

    # Enforce structure_mode rules for room_id
    target_structure_mode = getattr(target_center, 'structure_mode', None) or 'buildings_and_rooms'
    is_target_direct_venue = (target_structure_mode == 'open_area')
    if is_target_direct_venue and new_room:
        return jsonify({"error": "Open area centers do not use rooms; move directly to the center"}), 400
    if not is_target_direct_venue and not new_room:
        return jsonify({"error": f"Room ID is required for {target_center.center_type_name or 'room-based'} centers"}), 400

    # Check building status and mapping for buildings_and_rooms structure
    if target_structure_mode == 'buildings_and_rooms' and new_room:
        if not new_room.building:
            return jsonify({"error": "Cannot move to a room that is not linked to a building."}), 400
        if new_room.building.status != 'open':
            return jsonify({"error": f"Cannot move to a room in a building with status '{new_room.building.status}'. Only 'open' buildings can receive new assignments."}), 400
        if new_room.building.geom is None:
            return jsonify({"error": f"Cannot move to a room in '{new_room.building.name or 'this building'}' because the building is not mapped yet. Place the building on the map first."}), 400

    current_assignments = (
        db.session.query(EvacuationAssignment)
        .join(Resident, EvacuationAssignment.resident_id == Resident.id)
        .filter(Resident.family_id == family.id)
        .all()
    )
    if not current_assignments:
        return jsonify({"error": "Family has no active assignments to move. Use assign instead."}), 400

    old_room_id = current_assignments[0].room_id
    old_center_id = current_assignments[0].evacuation_center_id
    if new_room and old_room_id == new_room.id:
        return jsonify({"error": "Family is already in this room."}), 400
    if not new_room and old_room_id is None and old_center_id == target_center.id:
        return jsonify({"error": "Family is already assigned directly to this shelter."}), 400

    old_room = EvacuationCenterRoom.query.get(old_room_id) if old_room_id else None
    old_center = EvacuationCenter.query.get(old_center_id) if old_center_id else (old_room.evacuation_center if old_room else None)

    members_count = len(current_assignments)

    if new_room:
        target_usage = new_room.capacity_usage()
        if target_usage['available_slots'] < 1:
            db.session.rollback()
            return jsonify({
                "error": f"Target room has no family slots available ({new_room.family_slots} total, {target_usage['used_slots']} used).",
                "limit": "family_slots",
                "available_slots": target_usage['available_slots'],
                "needed_slots": 1,
            }), 400
        if target_usage['available_spaces'] < members_count:
            db.session.rollback()
            return jsonify({
                "error": f"Target room has only {target_usage['available_spaces']} people space(s) available; the household needs {members_count}.",
                "limit": "people_spaces",
                "available_spaces": target_usage['available_spaces'],
                "needed_spaces": members_count,
            }), 400
    else:
        active_ry_id = get_active_roster_year_id()
        target_occ_q = (
            db.session.query(func.count(EvacuationAssignment.id))
            .select_from(EvacuationAssignment)
            .outerjoin(Resident, EvacuationAssignment.resident_id == Resident.id)
            .outerjoin(Family, Resident.family_id == Family.id)
            .outerjoin(EvacuationCenterRoom, EvacuationAssignment.room_id == EvacuationCenterRoom.id)
            .filter(or_(
                EvacuationAssignment.evacuation_center_id == target_center.id,
                EvacuationCenterRoom.evacuation_center_id == target_center.id
            ))
        )
        if active_ry_id is not None:
            target_occ_q = target_occ_q.filter(active_assignment_year_filter(active_ry_id))
        target_occupancy = target_occ_q.scalar() or 0
        effective_cap = target_center.capacity or 0
        if effective_cap <= 0 or target_occupancy + members_count > effective_cap:
            remaining = max(effective_cap - target_occupancy, 0)
            return jsonify({
                "error": f"Target shelter does not have enough capacity. Available: {remaining}, Needed: {members_count}",
                "capacity": effective_cap,
                "occupied": target_occupancy,
                "available": remaining,
                "needed": members_count
            }), 400

    for assignment in current_assignments:
        assignment.room_id = new_room.id if new_room else None
        assignment.evacuation_center_id = target_center.id

    family.evacuation_status = "Assigned"
    user_id = get_jwt_identity()
    old_desc = (f"{old_center.name} - Room {old_room.room_number}" + (f" (floor {old_room.floor})" if old_room.floor is not None else "")) if (old_center and old_room) else ((f"Room {old_room.room_number}" + (f" (floor {old_room.floor})" if old_room.floor is not None else "")) if old_room else (old_center.name if old_center else "previous shelter"))
    new_desc = (f"{target_center.name} - Room {new_room.room_number}" + (f" (floor {new_room.floor})" if new_room and new_room.floor is not None else "")) if new_room else target_center.name
    db.session.add(SystemLog(
        user_id=user_id,
        action=f"Moved family '{family.head_name}' ({family.family_code}) from {old_desc} to {new_desc}"
    ))
    db.session.commit()

    return jsonify({
        "message": f"Family '{family.head_name}' moved to {new_desc} successfully.",
        "family_id": family.id,
        "center_id": target_center.id,
        "center_name": target_center.name,
        "room_id": new_room.id if new_room else None,
        "room_number": new_room.room_number if new_room else None,
        "floor": new_room.floor if new_room else None,
        "is_assigned": True,
        "assignment_status": "Assigned"
    }), 200


# =========================================================
# UNASSIGN / REMOVE FAMILY FROM ROOM
# =========================================================
@families_bp.route('/api/families/<int:family_id>/unassign', methods=['POST', 'DELETE'])
@role_required('admin', 'lgu_personnel')
def unassign_family(family_id):
    family = Family.query.get_or_404(family_id)

    current_assignments = (
        db.session.query(EvacuationAssignment)
        .join(Resident, EvacuationAssignment.resident_id == Resident.id)
        .filter(Resident.family_id == family.id)
        .all()
    )

    if not current_assignments:
        return jsonify({"message": "Family is not currently assigned to any room."}), 200

    room_id = current_assignments[0].room_id
    center_id = current_assignments[0].evacuation_center_id
    room = EvacuationCenterRoom.query.get(room_id) if room_id else None
    center = EvacuationCenter.query.get(center_id) if center_id else (room.evacuation_center if room else None)
    shelter_desc = (f"{center.name} - Room {room.room_number}" + (f" (floor {room.floor})" if room.floor is not None else "")) if (center and room) else ((f"Room {room.room_number}" + (f" (floor {room.floor})" if room.floor is not None else "")) if room else (center.name if center else "assigned shelter"))

    for assignment in current_assignments:
        db.session.delete(assignment)

    family.evacuation_status = "Unassigned"

    user_id = get_jwt_identity()
    db.session.add(SystemLog(
        user_id=user_id,
        action=f"Unassigned family '{family.head_name}' ({family.family_code}) from {shelter_desc}"
    ))
    db.session.commit()

    return jsonify({
        "message": f"Family '{family.head_name}' has been unassigned successfully.",
        "family_id": family.id,
        "is_assigned": False,
        "assignment_status": "Unassigned"
    }), 200


# =========================================================
# UPDATE FAMILY DETAILS
# =========================================================
@families_bp.route('/api/families/<int:family_id>', methods=['PUT'])
@role_required('admin', 'lgu_personnel')
def update_family(family_id):
    family = Family.query.get_or_404(family_id)
    data = request.get_json() or {}
    old_barangay_id = family.barangay_id

    if 'barangay_id' in data:
        try:
            bid = int(data['barangay_id'])
            brgy = db.session.get(Barangay, bid)
            if brgy:
                family.barangay_id = brgy.id
        except (ValueError, TypeError):
            pass

    if 'contact_number' in data:
        family.contact_number = str(data['contact_number'] or '').strip() or None

    residents = (
        Resident.query.filter_by(family_id=family.id)
        .order_by(Resident.is_head_of_family.desc(), Resident.id.asc())
        .all()
    )

    # Support changing the designated household head to an existing resident of this household
    head_resident_id = data.get('head_resident_id')
    if head_resident_id is not None and str(head_resident_id).strip() != '':
        try:
            target_head = next(
                (r for r in residents if r.id == int(head_resident_id)),
                None,
            )
        except (TypeError, ValueError):
            target_head = None
        if not target_head:
            return jsonify({"error": "Selected household head does not belong to this household."}), 400
        prev_rel = str(data.get('previous_head_relationship') or 'Family Member').strip() or 'Family Member'
        for r in residents:
            if r.id == target_head.id:
                r.is_head_of_family = True
                r.relationship_to_head = 'Household Head'
            elif r.is_head_of_family:
                r.is_head_of_family = False
                if _normalize_text(r.relationship_to_head) in {'self', 'household head', ''}:
                    r.relationship_to_head = prev_rel
        family.head_name = target_head.get_full_name()
    elif 'head_name' in data:
        head_name = re.sub(r'\s+', ' ', str(data.get('head_name') or '').strip())
        if head_name:
            # Check if head_name matches another existing member of this household
            matching_member = next(
                (r for r in residents if _normalize_text(r.get_full_name()) == _normalize_text(head_name)),
                None,
            )
            if matching_member and not matching_member.is_head_of_family:
                for r in residents:
                    if r.id == matching_member.id:
                        r.is_head_of_family = True
                        r.relationship_to_head = 'Household Head'
                    elif r.is_head_of_family:
                        r.is_head_of_family = False
                        if _normalize_text(r.relationship_to_head) in {'self', 'household head', ''}:
                            r.relationship_to_head = 'Family Member'
                family.head_name = matching_member.get_full_name()
            else:
                head_res = next((r for r in residents if r.is_head_of_family), residents[0] if residents else None)
                if head_res and _normalize_text(head_res.get_full_name()) != _normalize_text(head_name):
                    parsed_parts = _split_full_name(head_name)
                    if parsed_parts:
                        head_res.first_name = parsed_parts[0]
                        head_res.middle_name = parsed_parts[1]
                        head_res.last_name = parsed_parts[2]
                        head_res.suffix = None
                family.head_name = head_name

    if 'address' in data:
        family.address = str(data.get('address') or '').strip() or None
    if 'remarks' in data:
        family.remarks = str(data.get('remarks') or '').strip() or None
    if 'vulnerable_members' in data:
        family.vulnerable_members = str(data.get('vulnerable_members') or '').strip() or None

    head_resident = next(
        (resident for resident in residents if resident.is_head_of_family),
        residents[0] if residents else None,
    )
    if head_resident and 'alternate_contact' in data:
        head_resident.alternate_contact = str(data.get('alternate_contact') or '').strip() or None

    db.session.flush()
    _sync_household_and_barangay(family, old_barangay_id=old_barangay_id)

    user_id = get_jwt_identity()
    db.session.add(SystemLog(
        user_id=user_id,
        action=f"Updated family details for '{family.head_name}' ({family.family_code})"
    ))
    db.session.commit()

    return jsonify({
        "message": "Family details updated successfully.",
        "family": _serialize_family_detail(family)
    }), 200


# =========================================================
# DELETE FAMILY (SAFE CHECK)
# =========================================================
@families_bp.route('/api/families/<int:family_id>', methods=['DELETE'])
@role_required('admin', 'lgu_personnel')
def delete_family(family_id):
    family = Family.query.get_or_404(family_id)

    active_assignments = (
        db.session.query(EvacuationAssignment)
        .join(Resident, EvacuationAssignment.resident_id == Resident.id)
        .filter(Resident.family_id == family.id)
        .count()
    )
    if active_assignments > 0:
        return jsonify({
            "error": "Cannot delete family with active room assignment. Please unassign the family first."
        }), 400

    barangay_id = family.barangay_id
    head_name = family.head_name
    family_code = family.family_code

    Resident.query.filter_by(family_id=family.id).delete()
    db.session.delete(family)
    db.session.flush()

    _sync_barangay_population(barangay_id)

    user_id = get_jwt_identity()
    db.session.add(SystemLog(
        user_id=user_id,
        action=f"Deleted family '{head_name}' ({family_code})"
    ))
    db.session.commit()

    return jsonify({"message": f"Family '{head_name}' deleted successfully."}), 200


# =========================================================
# GET ROSTER YEARS (STAFF READ-ONLY)
# =========================================================
@families_bp.route('/api/roster-years', methods=['GET'])
@jwt_required()
@role_required('admin', 'lgu_personnel')
def get_roster_years():
    get_or_create_active_year()

    counts = dict(
        db.session.query(
            Family.roster_year_id,
            func.count(Family.id)
        )
        .group_by(Family.roster_year_id)
        .all()
    )

    res_counts = dict(
        db.session.query(
            Family.roster_year_id,
            func.count(Resident.id)
        )
        .join(Resident, Resident.family_id == Family.id)
        .group_by(Family.roster_year_id)
        .all()
    )

    years = RosterYear.query.order_by(RosterYear.year.desc()).all()
    return jsonify([
        {
            'id': y.id,
            'year': y.year,
            'is_active': bool(y.is_active),
            'households': counts.get(y.id, 0),
            'household_count': counts.get(y.id, 0),
            'residents': res_counts.get(y.id, 0),
            'resident_count': res_counts.get(y.id, 0),
        }
        for y in years
    ]), 200


# =========================================================
# CARRY OVER PREVIOUS ROSTER YEAR INTO ACTIVE YEAR (ADMIN)
# =========================================================
@families_bp.route('/api/roster-years/<int:source_year>/carry-over', methods=['POST'])
@jwt_required()
@role_required('admin')
def carry_over_roster_year(source_year):
    """
    Idempotently copy families and resident members from an archived census year
    into the current active census year. Existing family_codes in the active year
    are skipped (never overwritten), ResidentAccount logins are relinked to the
    new active-year resident rows, and shelter assignments can optionally carry
    over with fresh (unchecked-in) arrival status.
    """
    source_ry = RosterYear.query.filter_by(year=source_year).first()
    if not source_ry:
        return jsonify({'error': f'Census Year {source_year} was not found.'}), 404

    target_ry = get_or_create_active_year()
    if not target_ry:
        return jsonify({'error': 'Could not resolve the active census year.'}), 500

    if source_ry.id == target_ry.id:
        return jsonify({
            'error': f'Census Year {source_year} is already the active census year.'
        }), 400

    payload = request.get_json(silent=True) or {}
    include_assignments = payload.get('include_assignments', True)
    if isinstance(include_assignments, str):
        include_assignments = include_assignments.strip().lower() not in ('0', 'false', 'no', 'off')
    else:
        include_assignments = bool(include_assignments)

    raw_barangay_id = payload.get('barangay_id')
    barangay_filter_id = None
    if raw_barangay_id not in (None, ''):
        try:
            barangay_filter_id = int(raw_barangay_id)
        except (TypeError, ValueError):
            return jsonify({'error': 'Invalid barangay_id filter.'}), 400

    raw_family_ids = payload.get('family_ids')
    selected_family_ids = None
    if raw_family_ids is not None:
        if not isinstance(raw_family_ids, list):
            return jsonify({'error': 'family_ids must be a list of family IDs.'}), 400
        try:
            selected_family_ids = [int(fid) for fid in raw_family_ids]
        except (TypeError, ValueError):
            return jsonify({'error': 'Invalid family_ids list.'}), 400
        if len(selected_family_ids) == 0:
            return jsonify({'error': 'Select at least one family to carry over.'}), 400

    source_query = (
        Family.query.options(
            selectinload(Family.residents).selectinload(Resident.assignments)
        )
        .filter(Family.roster_year_id == source_ry.id)
        .order_by(Family.id.asc())
    )
    if barangay_filter_id is not None:
        source_query = source_query.filter(Family.barangay_id == barangay_filter_id)
    if selected_family_ids is not None:
        source_query = source_query.filter(Family.id.in_(selected_family_ids))

    source_families = source_query.all()
    if not source_families:
        return jsonify({
            'message': f'No families found in Census Year {source_ry.year} to carry over.',
            'source_year': source_ry.year,
            'target_year': target_ry.year,
            'copied_families': 0,
            'copied_residents': 0,
            'skipped_families': 0,
            'relinked_accounts': 0,
            'carried_assignments': 0,
        }), 200

    existing_codes = {
        _normalize_text(code)
        for (code,) in db.session.query(Family.family_code)
        .filter(Family.roster_year_id == target_ry.id)
        .all()
    }

    source_resident_ids = [
        res.id for fam in source_families for res in (fam.residents or [])
    ]
    accounts_by_resident_id = {}
    if source_resident_ids:
        for acct in ResidentAccount.query.filter(
            ResidentAccount.resident_id.in_(source_resident_ids)
        ).all():
            accounts_by_resident_id[acct.resident_id] = acct

    active_center_ids = set()
    active_room_ids = set()
    if include_assignments:
        active_center_ids = {
            cid for (cid,) in db.session.query(EvacuationCenter.id)
            .filter(EvacuationCenter.is_active.is_(True))
            .all()
        }
        active_room_ids = {
            rid for (rid,) in db.session.query(EvacuationCenterRoom.id)
            .filter(EvacuationCenterRoom.is_active.is_(True))
            .all()
        }

    actor_id = get_jwt_identity()
    try:
        actor_int = int(actor_id) if actor_id is not None else None
    except (TypeError, ValueError):
        actor_int = None

    copied_families = 0
    copied_residents = 0
    skipped_families = 0
    relinked_accounts = 0
    carried_assignments = 0

    for src_fam in source_families:
        norm_code = _normalize_text(src_fam.family_code)
        if norm_code in existing_codes:
            skipped_families += 1
            continue

        new_fam = Family(
            roster_year_id=target_ry.id,
            barangay_id=src_fam.barangay_id,
            family_code=src_fam.family_code,
            head_name=src_fam.head_name,
            member_count=src_fam.member_count,
            contact_number=src_fam.contact_number,
            evacuation_status='unassigned',
            address=src_fam.address,
            vulnerable_members=src_fam.vulnerable_members,
            remarks=src_fam.remarks,
            find_someone_opt_out=bool(src_fam.find_someone_opt_out),
            searchable=bool(src_fam.searchable),
            uploaded_by=actor_int or src_fam.uploaded_by,
        )
        db.session.add(new_fam)
        db.session.flush()
        existing_codes.add(norm_code)
        copied_families += 1

        family_has_carried_assignment = False
        for src_res in sorted(src_fam.residents or [], key=lambda r: r.id):
            new_res = Resident(
                family_id=new_fam.id,
                first_name=src_res.first_name,
                middle_name=src_res.middle_name,
                last_name=src_res.last_name,
                suffix=src_res.suffix,
                date_of_birth=src_res.date_of_birth,
                gender=src_res.gender,
                alternate_contact=src_res.alternate_contact,
                relationship_to_head=src_res.relationship_to_head,
                is_head_of_family=bool(src_res.is_head_of_family),
                is_pwd=bool(src_res.is_pwd),
                disability_type=src_res.disability_type,
                disability_notes=src_res.disability_notes,
                is_pregnant=bool(src_res.is_pregnant),
                is_lactating=bool(src_res.is_lactating),
                is_solo_parent=bool(src_res.is_solo_parent),
                needs_assistance=bool(src_res.needs_assistance),
                medical_notes=src_res.medical_notes,
                notes=src_res.notes,
            )
            db.session.add(new_res)
            db.session.flush()
            copied_residents += 1

            account = accounts_by_resident_id.get(src_res.id)
            if account is not None:
                account.resident_id = new_res.id
                relinked_accounts += 1

            if include_assignments and src_res.assignments:
                src_assign = src_res.assignments[0]
                target_center_id = (
                    src_assign.evacuation_center_id
                    if src_assign.evacuation_center_id in active_center_ids
                    else None
                )
                target_room_id = (
                    src_assign.room_id
                    if src_assign.room_id in active_room_ids
                    else None
                )
                if target_center_id is not None or target_room_id is not None:
                    db.session.add(
                        EvacuationAssignment(
                            resident_id=new_res.id,
                            evacuation_center_id=target_center_id,
                            room_id=target_room_id,
                            checked_in_at=None,
                        )
                    )
                    carried_assignments += 1
                    family_has_carried_assignment = True

        if family_has_carried_assignment:
            new_fam.evacuation_status = 'assigned'

    db.session.add(
        SystemLog(
            user_id=actor_int,
            action=(
                f"Carried over {copied_families} families ({copied_residents} residents) "
                f"from Census Year {source_ry.year} to {target_ry.year}"
            ),
        )
    )
    db.session.commit()

    parts = [
        f"Carried over {copied_families:,} famil{'y' if copied_families == 1 else 'ies'} "
        f"({copied_residents:,} resident{'s' if copied_residents != 1 else ''}) "
        f"from {source_ry.year} to {target_ry.year}."
    ]
    if skipped_families:
        parts.append(f"Skipped {skipped_families:,} already in {target_ry.year}.")
    if relinked_accounts:
        parts.append(f"Relinked {relinked_accounts:,} resident login account(s).")

    return jsonify({
        'message': ' '.join(parts),
        'source_year': source_ry.year,
        'target_year': target_ry.year,
        'copied_families': copied_families,
        'copied_residents': copied_residents,
        'skipped_families': skipped_families,
        'relinked_accounts': relinked_accounts,
        'carried_assignments': carried_assignments,
    }), 200


# =========================================================
# ARCHIVED-YEAR RESIDENT ACCOUNTS (ADMIN REVIEW / DEACTIVATE / RELINK)
# =========================================================
@families_bp.route('/api/roster-years/archived-accounts', methods=['GET'])
@jwt_required()
@role_required('admin')
def list_archived_year_resident_accounts():
    """List ResidentAccount records still linked to a previous (archived) roster year."""
    active_year = get_or_create_active_year()
    if not active_year:
        return jsonify({
            'active_year': None,
            'active_count': 0,
            'deactivated_count': 0,
            'total_count': 0,
            'accounts': [],
        }), 200

    rows = (
        db.session.query(ResidentAccount, Resident, Family, Barangay, RosterYear)
        .join(Resident, Resident.id == ResidentAccount.resident_id)
        .join(Family, Family.id == Resident.family_id)
        .join(Barangay, Barangay.id == Family.barangay_id)
        .join(RosterYear, RosterYear.id == Family.roster_year_id)
        .filter(Family.roster_year_id != active_year.id)
        .order_by(ResidentAccount.is_active.desc(), RosterYear.year.desc(), ResidentAccount.id.asc())
        .all()
    )

    if not rows:
        return jsonify({
            'active_year': active_year.year,
            'active_count': 0,
            'deactivated_count': 0,
            'total_count': 0,
            'accounts': [],
        }), 200

    # Preload unlinked active-year residents for instant relink suggestions
    linked_active_res_ids = {
        rid for (rid,) in db.session.query(ResidentAccount.resident_id).all()
    }
    active_residents = (
        db.session.query(Resident, Family, Barangay)
        .join(Family, Family.id == Resident.family_id)
        .join(Barangay, Barangay.id == Family.barangay_id)
        .filter(Family.roster_year_id == active_year.id)
        .all()
    )
    active_by_name = defaultdict(list)
    for act_res, act_fam, act_brgy in active_residents:
        if act_res.id in linked_active_res_ids:
            continue
        candidate = {
            'resident_id': act_res.id,
            'full_name': act_res.get_full_name(),
            'family_code': act_fam.family_code,
            'head_name': act_fam.head_name,
            'barangay_name': act_brgy.name,
        }
        full_key = _normalize_text(act_res.get_full_name())
        short_key = _normalize_text(f"{act_res.first_name} {act_res.last_name}")
        if full_key:
            active_by_name[full_key].append(candidate)
        if short_key and short_key != full_key:
            active_by_name[short_key].append(candidate)

    accounts_payload = []
    active_count = 0
    deactivated_count = 0
    for acct, res, fam, brgy, ry in rows:
        if acct.is_active:
            active_count += 1
        else:
            deactivated_count += 1

        full_key = _normalize_text(res.get_full_name())
        short_key = _normalize_text(f"{res.first_name} {res.last_name}")
        seen_ids = set()
        matches = []
        for cand in active_by_name.get(full_key, []) + active_by_name.get(short_key, []):
            if cand['resident_id'] not in seen_ids:
                seen_ids.add(cand['resident_id'])
                matches.append(cand)
            if len(matches) >= 5:
                break

        accounts_payload.append({
            'id': acct.id,
            'email': acct.email,
            'display_name': acct.display_name,
            'is_active': bool(acct.is_active),
            'last_login_at': to_utc_iso(acct.last_login_at),
            'resident_id': res.id,
            'resident_name': res.get_full_name(),
            'family_id': fam.id,
            'family_code': fam.family_code,
            'head_name': fam.head_name,
            'barangay_id': brgy.id,
            'barangay_name': brgy.name,
            'roster_year': ry.year,
            'active_matches': matches,
        })

    return jsonify({
        'active_year': active_year.year,
        'active_count': active_count,
        'deactivated_count': deactivated_count,
        'total_count': len(accounts_payload),
        'accounts': accounts_payload,
    }), 200


@families_bp.route('/api/roster-years/archived-accounts/deactivate', methods=['POST'])
@jwt_required()
@role_required('admin')
def deactivate_archived_year_resident_accounts():
    """Soft-deactivate ResidentAccounts still linked to an archived roster year."""
    active_year = get_or_create_active_year()
    if not active_year:
        return jsonify({'error': 'No active census year configured.'}), 400

    payload = request.get_json(silent=True) or {}
    deactivate_all = bool(payload.get('deactivate_all'))
    raw_ids = payload.get('account_ids')

    query = (
        ResidentAccount.query
        .join(Resident, Resident.id == ResidentAccount.resident_id)
        .join(Family, Family.id == Resident.family_id)
        .filter(
            Family.roster_year_id != active_year.id,
            ResidentAccount.is_active.is_(True),
        )
    )

    if not deactivate_all:
        if not isinstance(raw_ids, list) or len(raw_ids) == 0:
            return jsonify({'error': 'Provide account_ids or set deactivate_all to true.'}), 400
        try:
            id_list = [int(aid) for aid in raw_ids]
        except (TypeError, ValueError):
            return jsonify({'error': 'Invalid account_ids list.'}), 400
        query = query.filter(ResidentAccount.id.in_(id_list))

    targets = query.all()
    for acct in targets:
        acct.is_active = False

    if targets:
        db.session.add(SystemLog(
            user_id=_parse_uploader_id(get_jwt_identity()),
            action=(
                f"Deactivated {len(targets)} archived-year resident account(s) "
                f"not listed in Census Year {active_year.year}"
            )[:255],
        ))
        db.session.commit()

    return jsonify({
        'message': (
            f"Deactivated {len(targets)} previous-year resident account(s)."
            if targets
            else "No active previous-year resident accounts needed deactivation."
        ),
        'deactivated_count': len(targets),
        'active_year': active_year.year,
    }), 200


@families_bp.route('/api/roster-years/archived-accounts/<int:account_id>/relink', methods=['POST'])
@jwt_required()
@role_required('admin')
def relink_archived_year_resident_account(account_id):
    """Relink a previous-year ResidentAccount to an unlinked Resident in the active roster year."""
    active_year = get_or_create_active_year()
    if not active_year:
        return jsonify({'error': 'No active census year configured.'}), 400

    acct = db.session.get(ResidentAccount, account_id)
    if not acct:
        return jsonify({'error': 'Resident account not found.'}), 404

    payload = request.get_json(silent=True) or {}
    try:
        target_resident_id = int(payload.get('resident_id'))
    except (TypeError, ValueError):
        return jsonify({'error': 'A valid active-year resident_id is required.'}), 400

    reactivate = payload.get('reactivate', True)
    reactivate = bool(reactivate) if not isinstance(reactivate, str) else reactivate.strip().lower() not in ('0', 'false', 'no', 'off')

    target_res = db.session.get(Resident, target_resident_id)
    if not target_res or not target_res.family or target_res.family.roster_year_id != active_year.id:
        return jsonify({
            'error': f'Selected resident does not belong to the active Census Year {active_year.year}.'
        }), 400

    conflict = ResidentAccount.query.filter(
        ResidentAccount.resident_id == target_res.id,
        ResidentAccount.id != acct.id,
    ).first()
    if conflict:
        return jsonify({'error': 'That active-year resident is already linked to another account.'}), 409

    acct.resident_id = target_res.id
    if reactivate:
        acct.is_active = True

    db.session.add(SystemLog(
        user_id=_parse_uploader_id(get_jwt_identity()),
        action=(
            f"Relinked resident account {acct.email} to '{target_res.get_full_name()}' "
            f"in Census Year {active_year.year}"
        )[:255],
    ))
    db.session.commit()

    return jsonify({
        'message': f"Relinked {acct.email} to {target_res.get_full_name()} ({active_year.year}).",
        'account_id': acct.id,
        'resident_id': target_res.id,
        'is_active': bool(acct.is_active),
        'active_year': active_year.year,
    }), 200


