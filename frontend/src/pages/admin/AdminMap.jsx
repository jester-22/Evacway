import { useState, useEffect, useMemo, useRef, useCallback } from "react";
import { Link, useLocation, useNavigate } from "react-router-dom";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { appAlert, appConfirm } from "../../utils/appDialog";
import { resolveCenterStructureMode } from "../../components/EvacuationCenter/utils";
import {
  Plus,
  LifeBuoy,
  AlertTriangle,
  Search,
  X,
  PanelLeftClose,
  Building2,
  Home,
  Landmark,
  Pencil,
  MapPin,
  AlertCircle,
  ExternalLink,
  ChevronRight,
  ChevronDown,
  ChevronUp,
} from "lucide-react";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import {
  faSearch,
  faXmark,
  faHouseFlag,
  faLocationDot,
  faArrowUpRightFromSquare,
  faUpRightAndDownLeftFromCenter,
  faDownLeftAndUpRightToCenter,
  faDrawPolygon,
  faCheck,
  faArrowLeft,
  faArrowRight,
  faRotateLeft,
  faChevronLeft,
  faMapPin,
  faDoorOpen,
  faPlay,
  faArrowsUpDownLeftRight,
  faTrashCan,
  faPhone,
  faLayerGroup,
  faEye,
  faChevronRight,
  faArrowsRotate,
  faCircleExclamation,
  faHome,
  faPlaceOfWorship,
  faWarehouse,
  faBuilding,
} from "@fortawesome/free-solid-svg-icons";
import {
  MapControlButton,
  MapOverlayPanel,
  StatusPill,
  ProgressBar,
  SegmentedControl,
} from "../../components/ui";

import { api } from "../../services/api";
import { useAuth } from "../../context/AuthContext";
import {
  queryKeys,
  invalidateEvacuationQueries,
  useEvacuationCenters,
  useHazardZones,
  useNotifications,
  useHazardReports,
  usePublicHazardReports,
  useRooms,
  useRoomsForCenters,
  useRoomFamilies,
  useBuildingsForCenters,
  useSogodBoundary,
  useRescueRequests,
  useBarangays,
} from "../../hooks/useEvacuationQueries";
import Sidebar from "../../components/Sidebar/Sidebar";
import DashboardMap, {
  isCenterMapped,
  getOccupancyStatus,
  getCenterCoordinates,
  isPointInOrNearPolygon,
  isBuildingInsideCenter,
} from "../../components/DashboardMap/DashboardMap";
import CenterPlacementFlow, { polygonToPoints } from "../../components/CenterPlacementFlow/CenterPlacementFlow";
import RoomDetailsModal from "../../components/EvacuationCenter/RoomDetailsModal";
import BuildingDetailsModal from "../../components/BuildingDetailsModal/BuildingDetailsModal";
import { CenterFormModal } from "../../components/EvacuationCenter/CenterModals";
import { displayEntityName } from "../../utils/displayEntityName";
import { snapLngLatToPolygonEdge } from "../../utils/polygonSnap";
import { hasActiveRoadClosure } from "../../components/mapReports/mapReports";
import "../resident/ResidentHome.css";
import "../../components_css/AdminMap.css";

function naturalCompare(a, b) {
  const numA = String(a?.room_number || "").trim();
  const numB = String(b?.room_number || "").trim();
  return numA.localeCompare(numB, undefined, { numeric: true, sensitivity: "base" });
}

function getPolygonCentroid(geometry) {
  if (!geometry || !geometry.coordinates) return null;
  const coords =
    geometry.type === "Polygon"
      ? geometry.coordinates[0]
      : Array.isArray(geometry.coordinates[0]?.[0])
        ? geometry.coordinates[0][0]
        : geometry.coordinates[0];
  if (!coords || !Array.isArray(coords) || coords.length === 0) return null;
  let sumLng = 0;
  let sumLat = 0;
  let count = 0;
  coords.forEach((pt) => {
    if (Array.isArray(pt) && pt.length >= 2) {
      sumLng += Number(pt[0]);
      sumLat += Number(pt[1]);
      count++;
    }
  });
  if (count === 0) return null;
  return {
    latitude: sumLat / count,
    longitude: sumLng / count,
    zoom: 18,
    noPin: true,
    requestedAt: Date.now(),
  };
}

/**
 * Checks whether a point is inside a polygon using ray-casting algorithm.
 * Returns true if point is inside or on the boundary.
 */
function isPointInPolygon(point, polygonPoints) {
  if (!polygonPoints || polygonPoints.length < 3) return true;

  const x = Number(point?.lng ?? point?.longitude);
  const y = Number(point?.lat ?? point?.latitude);
  if (!Number.isFinite(x) || !Number.isFinite(y)) return false;

  // Ray-casting for point-in-polygon
  let inside = false;
  for (let i = 0, j = polygonPoints.length - 1; i < polygonPoints.length; j = i++) {
    const xi = Number(polygonPoints[i].lng ?? polygonPoints[i].longitude);
    const yi = Number(polygonPoints[i].lat ?? polygonPoints[i].latitude);
    const xj = Number(polygonPoints[j].lng ?? polygonPoints[j].longitude);
    const yj = Number(polygonPoints[j].lat ?? polygonPoints[j].latitude);

    const intersect =
      yi > y !== yj > y && x < ((xj - xi) * (y - yi)) / (yj - yi) + xi;
    if (intersect) inside = !inside;
  }
  return inside;
}

/**
 * Checks whether a [lng, lat] coordinate is inside a GeoJSON Polygon / MultiPolygon coordinates structure.
 */
function isPointInGeoPolygon(point, coordinates) {
  if (!point || !coordinates || !Array.isArray(coordinates)) return false;
  const [x, y] = point;

  function checkRing(ring) {
    if (!ring || ring.length < 3) return false;
    let inside = false;
    for (let i = 0, j = ring.length - 1; i < ring.length; j = i++) {
      const xi = Number(ring[i][0]);
      const yi = Number(ring[i][1]);
      const xj = Number(ring[j][0]);
      const yj = Number(ring[j][1]);
      const intersect = ((yi > y) !== (yj > y)) && (x < ((xj - xi) * (y - yi)) / (yj - yi) + xi);
      if (intersect) inside = !inside;
    }
    return inside;
  }

  if (Array.isArray(coordinates[0]) && typeof coordinates[0][0] === "number") {
    return checkRing(coordinates);
  }
  if (Array.isArray(coordinates[0]) && Array.isArray(coordinates[0][0]) && typeof coordinates[0][0][0] === "number") {
    return checkRing(coordinates[0]);
  }
  if (Array.isArray(coordinates[0]) && Array.isArray(coordinates[0][0]) && Array.isArray(coordinates[0][0][0])) {
    return coordinates.some((poly) => checkRing(poly[0]));
  }
  return false;
}

/**
 * Validates that all building vertices and edges stay strictly inside the center boundary.
 * Returns { valid: boolean, invalidPoints: Array<{index, point}> }
 */
function validateBuildingInsideCenter(buildingPoints, centerPoints) {
  if (!centerPoints || centerPoints.length < 3) return { valid: true, invalidPoints: [] };
  const invalidPoints = [];
  buildingPoints.forEach((point, index) => {
    if (!isPointInOrNearPolygon(point, centerPoints, 0.1)) {
      invalidPoints.push({ index, point });
    }
  });
  const edgesInside = isBuildingInsideCenter(buildingPoints, centerPoints, true);
  return { valid: invalidPoints.length === 0 && edgesInside, invalidPoints };
}

const MOBILE_BREAKPOINT = 768;

function useIsMobile(breakpoint = MOBILE_BREAKPOINT) {
  const [isMobile, setIsMobile] = useState(
    typeof window !== "undefined" ? window.innerWidth <= breakpoint : false
  );

  useEffect(() => {
    function handleResize() {
      setIsMobile(window.innerWidth <= breakpoint);
    }
    window.addEventListener("resize", handleResize);
    return () => window.removeEventListener("resize", handleResize);
  }, [breakpoint]);

  return isMobile;
}

export { isCenterMapped, getOccupancyStatus, getCenterCoordinates };

export default function AdminMap() {
  const location = useLocation();
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { user, logout } = useAuth();
  const isAdmin = user?.role === "admin";
  const isLgu = user?.role === "lgu_personnel";
  const canManageRooms = isAdmin || isLgu;
  const basePath = isAdmin ? "/admin" : "/lgu";
  const isMobile = useIsMobile();

  const searchParams = useMemo(
    () => new URLSearchParams(location.search),
    [location.search]
  );
  const deepLinkedCenterId = searchParams.get("center");
  const deepLinkedBuildingId = searchParams.get("building");
  const initialMode = searchParams.get("mode");
  const notificationId = searchParams.get("notificationId");
  const deepLinkedLat = searchParams.get("lat");
  const deepLinkedLng = searchParams.get("lng");
  const deepLinkedHazardId = searchParams.get("hazard");
  const deepLinkedRescueId = searchParams.get("rescue");
  const deepLinkedHighlight = searchParams.get("highlight") === "1";
  const deepLinkedType = searchParams.get("type");
  const deepLinkedBarangay = searchParams.get("barangay");
  const deepLinkedStatus = (searchParams.get("status") || "").toLowerCase();

  // Geocoded barangay fallback state for deep linked coordinates
  const [geoBarangay, setGeoBarangay] = useState("");

  // Centers & hazard zones data
  const centersQuery = useEvacuationCenters(true);
  const hazardZonesQuery = useHazardZones();
  const { data: sogodBoundary = null } = useSogodBoundary();
  const allHazardReportsQuery = useHazardReports("all", {
    refetchInterval: 30000,
    refetchIntervalInBackground: false,
  });
  const publicHazardReportsQuery = usePublicHazardReports({
    enabled: Boolean(deepLinkedHazardId),
  });
  const notificationsQuery = useNotifications({
    enabled: Boolean(notificationId),
  });

  const centers = centersQuery.data ?? null;
  const hazardZones = hazardZonesQuery.data ?? null;
  const { rooms: allLoadedRooms } = useRoomsForCenters(centers);
  const { buildingsGeoJSON, isLoading: buildingsLoading, refetch: refetchBuildings } = useBuildingsForCenters(centers);

  // Map of center ID -> active room count for list rows
  const roomsCountByCenterId = useMemo(() => {
    const counts = {};
    if (Array.isArray(allLoadedRooms)) {
      allLoadedRooms.forEach((r) => {
        const cId = r.evacuation_center_id;
        if (cId != null && r.is_active !== false) {
          counts[cId] = (counts[cId] || 0) + 1;
        }
      });
    }
    return counts;
  }, [allLoadedRooms]);

  // Map of center ID -> active building count & mapped/unmapped breakdown for list rows
  const buildingsCountByCenterId = useMemo(() => {
    const counts = {};
    if (buildingsGeoJSON?.features) {
      buildingsGeoJSON.features.forEach((b) => {
        const cId = b.properties?.evacuation_center_id;
        if (cId != null) {
          counts[cId] = (counts[cId] || 0) + 1;
        }
      });
    }
    return counts;
  }, [buildingsGeoJSON]);

  const buildingStatsByCenterId = useMemo(() => {
    const stats = {};
    if (buildingsGeoJSON?.features) {
      buildingsGeoJSON.features.forEach((b) => {
        const cId = b.properties?.evacuation_center_id;
        if (cId == null) return;
        if (!stats[cId]) stats[cId] = { total: 0, mapped: 0, unmapped: 0 };
        stats[cId].total += 1;
        const isMapped = Boolean(
          (b.geometry &&
            Array.isArray(b.geometry.coordinates) &&
            b.geometry.coordinates.length > 0) ||
            b.properties?.is_mapped
        );
        if (isMapped) stats[cId].mapped += 1;
        else stats[cId].unmapped += 1;
      });
    }
    if (centers?.features) {
      centers.features.forEach((c) => {
        const props = c.properties || c;
        const cId = props.id ?? c.id;
        if (cId == null || stats[cId]) return;
        if (Array.isArray(props.buildings)) {
          const total = props.buildings.length;
          const mapped = props.buildings.filter((b) => Boolean(b?.is_mapped)).length;
          stats[cId] = { total, mapped, unmapped: Math.max(0, total - mapped) };
        } else if (props.building_count != null) {
          const total = Number(props.building_count || 0);
          const unmapped = Number(props.unmapped_building_count || 0);
          const mapped = Number(props.mapped_building_count ?? Math.max(0, total - unmapped));
          stats[cId] = { total, mapped, unmapped };
        }
      });
    }
    return stats;
  }, [buildingsGeoJSON, centers]);

  const unmappedBuildingsSummary = useMemo(() => {
    let totalUnmappedBuildings = 0;
    let centersWithUnmappedBuildings = 0;
    if (centers?.features) {
      centers.features.forEach((c) => {
        const props = c.properties || c;
        const cId = props.id ?? c.id;
        const cType = props.center_type || "campus";
        if (cType !== "campus") return;
        const st = buildingStatsByCenterId[cId];
        const unmapped = st ? st.unmapped : Number(props.unmapped_building_count || 0);
        if (unmapped > 0) {
          totalUnmappedBuildings += unmapped;
          centersWithUnmappedBuildings += 1;
        }
      });
    }
    return { totalUnmappedBuildings, centersWithUnmappedBuildings };
  }, [centers, buildingStatsByCenterId]);

  // Unmapped centers count for sidebar badge
  const unmappedCentersCount = useMemo(() => {
    if (!centers?.features) return 0;
    return centers.features.filter((c) => !isCenterMapped(c)).length;
  }, [centers]);

  // Rescue requests query for action bar badge & map overlay markers
  const rescueRequestsQuery = useRescueRequests();
  const activeRescueRequests = useMemo(() => {
    const data = rescueRequestsQuery.data;
    const list = Array.isArray(data)
      ? data
      : Array.isArray(data?.data)
        ? data.data
        : Array.isArray(data?.requests)
          ? data.requests
          : [];
    return list.filter((r) => {
      const s = String(r.status || "").toLowerCase();
      return s !== "resolved" && s !== "completed" && s !== "cancelled";
    });
  }, [rescueRequestsQuery.data]);

  const openRescueCount = useMemo(() => {
    return activeRescueRequests.filter((r) => {
      const s = String(r.status || "").toLowerCase();
      return s === "pending" || s === "open";
    }).length;
  }, [activeRescueRequests]);

  // Pending hazard reports awaiting staff review
  const pendingHazardReports = useMemo(() => {
    const data = allHazardReportsQuery.data;
    const list = Array.isArray(data)
      ? data
      : Array.isArray(data?.data)
        ? data.data
        : Array.isArray(data?.reports)
          ? data.reports
          : [];
    return list.filter(
      (r) => String(r?.status || "").toLowerCase() === "pending"
    );
  }, [allHazardReportsQuery.data]);

  // Barangays data for Add Center wizard
  const { data: barangaysData = [] } = useBarangays();

  // Match hazard report across both admin and public queries
  const matchedHazardReport = useMemo(() => {
    if (!deepLinkedHazardId) return null;
    const all = [
      ...(Array.isArray(allHazardReportsQuery.data)
        ? allHazardReportsQuery.data
        : allHazardReportsQuery.data?.data ||
        allHazardReportsQuery.data?.reports ||
        []),
      ...(Array.isArray(publicHazardReportsQuery.data)
        ? publicHazardReportsQuery.data
        : publicHazardReportsQuery.data?.data ||
        publicHazardReportsQuery.data?.reports ||
        []),
    ];
    return (
      all.find((r) => String(r.id) === String(deepLinkedHazardId)) || null
    );
  }, [
    deepLinkedHazardId,
    allHazardReportsQuery.data,
    publicHazardReportsQuery.data,
  ]);

  const matchedRescueRequest = useMemo(() => {
    if (!deepLinkedRescueId) return null;
    const data = rescueRequestsQuery.data;
    const list = Array.isArray(data)
      ? data
      : Array.isArray(data?.data)
        ? data.data
        : Array.isArray(data?.requests)
          ? data.requests
          : [];
    return list.find((r) => String(r.id) === String(deepLinkedRescueId)) || null;
  }, [deepLinkedRescueId, rescueRequestsQuery.data]);

  // Match hazard zone features
  const matchedHazardZone = useMemo(() => {
    if (!deepLinkedHazardId || !hazardZones?.features) return null;
    return (
      hazardZones.features.find((f) => {
        const id = f.properties?.id ?? f.id;
        return String(id) === String(deepLinkedHazardId);
      }) || null
    );
  }, [deepLinkedHazardId, hazardZones]);

  // Selected center for map & summary card
  const [selectedCenter, setSelectedCenter] = useState(null);
  const [mapFocusLocation, setMapFocusLocation] = useState(null);

  // Detailed rooms for the selected center
  const selectedCenterId =
    selectedCenter?.properties?.id ?? selectedCenter?.id ?? null;
  const centerBuildings = useMemo(() => {
    if (!buildingsGeoJSON?.features || !selectedCenterId) return [];
    return buildingsGeoJSON.features.filter(
      (feature) =>
        String(feature.properties?.evacuation_center_id) ===
        String(selectedCenterId)
    );
  }, [buildingsGeoJSON, selectedCenterId]);
  const navigateToCenterStructure = useCallback((center) => {
    const props = center?.properties || center || {};
    const centerId = props.id ?? center?.id;
    if (centerId == null) return;
    navigate(`${basePath}/evacuation-centers/${encodeURIComponent(centerId)}?tab=structure`);
  }, [basePath, navigate]);
  const selectedCenterRoomsQuery = useRooms(selectedCenterId, {
    enabled: Boolean(selectedCenterId),
  });
  const selectedCenterRooms = useMemo(() => {
    if (
      Array.isArray(selectedCenterRoomsQuery.data) &&
      selectedCenterRoomsQuery.data.length > 0
    ) {
      return selectedCenterRoomsQuery.data.filter((r) => r.is_active !== false);
    }
    if (Array.isArray(allLoadedRooms) && selectedCenterId) {
      return allLoadedRooms.filter(
        (r) =>
          String(r.evacuation_center_id) === String(selectedCenterId) &&
          r.is_active !== false
      );
    }
    return [];
  }, [selectedCenterRoomsQuery.data, allLoadedRooms, selectedCenterId]);

  const selectedCenterMappedRooms = useMemo(() => {
    return selectedCenterRooms.filter(
      (r) => r.latitude != null && r.longitude != null
    );
  }, [selectedCenterRooms]);

  // Filters & Search (active centers tab lives in URL: ?centers=all | mapped | not-mapped)
  const [searchQuery, setSearchQuery] = useState("");
  const rawCentersTab = searchParams.get("centers");
  const filter =
    rawCentersTab === "mapped" || rawCentersTab === "not-mapped"
      ? rawCentersTab
      : "all";
  const setFilter = useCallback(
    (nextTab) => {
      const normalized =
        nextTab === "mapped" || nextTab === "not-mapped" ? nextTab : "all";
      const nextParams = new URLSearchParams(location.search);
      nextParams.set("centers", normalized);
      const qs = nextParams.toString();
      navigate(`${location.pathname}${qs ? `?${qs}` : ""}`, { replace: true });
    },
    [location.pathname, location.search, navigate]
  );
  const [geocodingResults, setGeocodingResults] = useState([]);
  const [geocodingLoading, setGeocodingLoading] = useState(false);

  // Panel state: collapsed by default on initial load (unless deep-linked on >=1024px) and auto-collapsed below 1024px
  const [panelCollapsed, setPanelCollapsed] = useState(() => {
    if (typeof window !== "undefined" && window.innerWidth < 1024) {
      return true;
    }
    return !deepLinkedCenterId && !deepLinkedBuildingId;
  });

  useEffect(() => {
    if (typeof window === "undefined" || !window.matchMedia) return;
    const mq = window.matchMedia("(max-width: 1023px)");
    const handleViewportChange = (e) => {
      if (e.matches) {
        setPanelCollapsed(true);
      }
    };
    if (mq.matches) {
      setPanelCollapsed(true);
    }
    mq.addEventListener("change", handleViewportChange);
    return () => mq.removeEventListener("change", handleViewportChange);
  }, []);
  const [panelSubView, setPanelSubView] = useState("details"); // "details" | "map_rooms"
  const previousSubViewRef = useRef("details");

  // Mobile Bottom Sheet state: closed by default
  const [bottomSheetOpen, setBottomSheetOpen] = useState(false);

  // Center Details Modal state (Phase 2)
  const [centerModalOpen, setCenterModalOpen] = useState(false);
  const [expandedCenterFamilyIds, setExpandedCenterFamilyIds] = useState({});
  const centerModalDialogRef = useRef(null);
  const centerModalTriggerRef = useRef(null);

  const selectedCenterDetailsQuery = useQuery({
    queryKey: ["evacuation-center-details", selectedCenterId],
    queryFn: () => api.getEvacuationCenter(selectedCenterId),
    enabled: Boolean(selectedCenterId && centerModalOpen),
    staleTime: 10_000,
  });

  const handleCloseCenterModal = useCallback(() => {
    setCenterModalOpen(false);
    const trigger = centerModalTriggerRef.current;
    if (trigger && typeof trigger.focus === "function") {
      setTimeout(() => {
        try {
          trigger.focus();
        } catch (e) { }
      }, 0);
    }
  }, []);

  useEffect(() => {
    if (centerModalOpen && centerModalDialogRef.current) {
      const timer = setTimeout(() => {
        try {
          centerModalDialogRef.current?.focus();
        } catch (e) { }
      }, 20);
      return () => clearTimeout(timer);
    }
  }, [centerModalOpen]);

  // Room Details Modal state (Completely independent of center card!)
  const [roomModalOpen, setRoomModalOpen] = useState(false);

  // Mobile Centers panel sheet state (opens on trigger pill)
  const [mobileCentersSheetOpen, setMobileCentersSheetOpen] = useState(
    Boolean(isMobile && (deepLinkedCenterId || deepLinkedBuildingId))
  );
  const [centerPanelScrolled, setCenterPanelScrolled] = useState(false);

  // Mobile Centers sheet touch drag-to-close handling
  const sheetTouchStartYRef = useRef(0);
  const sheetTouchCurrentYRef = useRef(0);
  const mobileSheetRef = useRef(null);

  const handleDragHandleTouchStart = useCallback((e) => {
    sheetTouchStartYRef.current = e.touches[0].clientY;
    sheetTouchCurrentYRef.current = e.touches[0].clientY;
    if (mobileSheetRef.current) {
      mobileSheetRef.current.style.transition = "none";
    }
  }, []);

  const handleDragHandleTouchMove = useCallback((e) => {
    sheetTouchCurrentYRef.current = e.touches[0].clientY;
    const deltaY = sheetTouchCurrentYRef.current - sheetTouchStartYRef.current;
    if (deltaY > 0 && mobileSheetRef.current) {
      mobileSheetRef.current.style.transform = `translate(-50%, ${deltaY}px)`;
    }
  }, []);

  const handleDragHandleTouchEnd = useCallback(() => {
    const deltaY = sheetTouchCurrentYRef.current - sheetTouchStartYRef.current;
    if (mobileSheetRef.current) {
      mobileSheetRef.current.style.transition =
        "transform 0.2s cubic-bezier(0.16, 1, 0.3, 1)";
    }
    if (deltaY > 60) {
      if (mobileSheetRef.current) {
        mobileSheetRef.current.style.transform = "translate(-50%, 100%)";
      }
      setTimeout(() => {
        setMobileCentersSheetOpen(false);
        if (mobileSheetRef.current) {
          mobileSheetRef.current.style.transform = "";
        }
      }, 150);
    } else {
      if (mobileSheetRef.current) {
        mobileSheetRef.current.style.transform = "translate(-50%, 0)";
      }
    }
  }, []);

  // Add Evacuation Center modal state (4-step wizard)
  const [addCenterModalOpen, setAddCenterModalOpen] = useState(false);
  const [addCenterForm, setAddCenterForm] = useState({
    name: "",
    center_type: "campus",
    barangay_ids: [],
    capacity: "",
    building_material: "",
    contact_number: "",
    owner_name: "",
    amenities: [],
  });
  const [savingAddCenter, setSavingAddCenter] = useState(false);
  const [addCenterError, setAddCenterError] = useState("");

  const handleOpenAddCenter = useCallback(() => {
    setAddCenterForm({
      name: "",
      center_type: "campus",
      barangay_ids: [],
      capacity: "",
      building_material: "",
      contact_number: "",
      owner_name: "",
      amenities: [],
    });
    setAddCenterError("");
    setAddCenterModalOpen(true);
  }, []);

  const handleSaveAddCenter = useCallback(async (e) => {
    if (e && e.preventDefault) e.preventDefault();
    setSavingAddCenter(true);
    setAddCenterError("");
    try {
      const payload = {
        name: addCenterForm.name,
        center_type: addCenterForm.center_type,
        barangay_ids: addCenterForm.barangay_ids,
        capacity: addCenterForm.capacity ? Number(addCenterForm.capacity) : 0,
        building_material: addCenterForm.building_material || null,
        contact_number: addCenterForm.contact_number || null,
        owner_name: addCenterForm.owner_name || null,
        amenities: addCenterForm.amenities || [],
      };
      const created = await api.createEvacuationCenter(payload);
      await invalidateEvacuationQueries(queryClient);
      setAddCenterModalOpen(false);
      const centerObj = created?.center || created?.data || created;
      if (centerObj) {
        startPlacementFlow(centerObj);
      }
    } catch (err) {
      setAddCenterError(err.message || "Failed to create evacuation center");
    } finally {
      setSavingAddCenter(false);
    }
  }, [addCenterForm, queryClient]);

  // Staff Hazard Actions
  const handleVerifyReport = useCallback(async (report) => {
    const ok = await appConfirm(
      `Validate Incident #${report.id}? This will mark the hazard report as Validated and automatically close affected road segments within 100m.`,
      {
        title: `Validate Incident #${report.id}?`,
        confirmText: "Confirm Validate",
        tone: "info",
      }
    );
    if (!ok) return false;
    try {
      const result = await api.validateHazardReport(report.id, "validated");
      queryClient.invalidateQueries({ queryKey: ["hazard-reports"] });
      queryClient.invalidateQueries({ queryKey: ["hazard-zones"] });
      queryClient.invalidateQueries({ queryKey: ["road-segments"] });
      if (result?.closed_roads?.length > 0) {
        await appAlert(
          "The following road(s) were automatically closed due to this confirmed hazard:",
          {
            title: "Road(s) Automatically Closed",
            tone: "warning",
            items: result.closed_roads,
          }
        );
      }
      return result;
    } catch (err) {
      console.error("Failed to verify hazard report:", err);
      await appAlert(err.message || "Failed to validate hazard report.", {
        title: "Validation Failed",
        tone: "danger",
      });
      return false;
    }
  }, [queryClient]);

  const handleResolveReport = useCallback(async (report) => {
    const hasClosedRoads = hasActiveRoadClosure(report);
    const ok = await appConfirm(
      hasClosedRoads
        ? `Mark Incident #${report.id} as resolved and reopen the affected road(s) for evacuation routing?`
        : `Mark Incident #${report.id} as resolved?`,
      {
        title: `Resolve Incident #${report.id}?`,
        confirmText: hasClosedRoads ? "Resolve & Reopen Road" : "Confirm Resolve",
        tone: "success",
      }
    );
    if (!ok) return false;
    try {
      let result = null;
      if (hasClosedRoads) {
        result = await api.reopenRoad(report.id);
      } else {
        result = await api.validateHazardReport(report.id, "resolved");
      }
      queryClient.invalidateQueries({ queryKey: ["hazard-reports"] });
      queryClient.invalidateQueries({ queryKey: ["hazard-zones"] });
      queryClient.invalidateQueries({ queryKey: ["road-segments"] });
      if (result?.reopened_roads?.length > 0) {
        await appAlert(
          "The following road(s) have been reopened for evacuation routing:",
          {
            title: "Incident Resolved · Road(s) Reopened",
            tone: "success",
            items: result.reopened_roads,
          }
        );
      }
      return true;
    } catch (err) {
      console.error("Failed to resolve hazard report:", err);
      await appAlert(err.message || "Failed to resolve hazard report.", {
        title: "Resolution Failed",
        tone: "danger",
      });
      return false;
    }
  }, [queryClient]);

  const handleEditReport = useCallback((report) => {
    navigate(`${basePath}?tab=reports&hazard=${report.id}`);
  }, [navigate, basePath]);

  const staffActions = useMemo(() => ({
    isStaff: true,
    isAdmin,
    onVerify: handleVerifyReport,
    onResolve: handleResolveReport,
    onEdit: handleEditReport,
  }), [isAdmin, handleVerifyReport, handleResolveReport, handleEditReport]);

  const handleAdvanceRescueStatus = useCallback(async (rescue, nextStatus) => {
    await api.updateRescueRequest(rescue.id, nextStatus);
    queryClient.invalidateQueries({ queryKey: queryKeys.rescueRequests });
  }, [queryClient]);

  const handleOpenRescueAlerts = useCallback((rescue) => {
    navigate(`${basePath}?tab=rescue&rescue=${rescue.id}`);
  }, [navigate, basePath]);

  const rescueActions = useMemo(() => ({
    onAdvanceStatus: handleAdvanceRescueStatus,
    onOpenInRescueAlerts: handleOpenRescueAlerts,
  }), [handleAdvanceRescueStatus, handleOpenRescueAlerts]);

  // Placement Flow state
  const [isMapping, setIsMapping] = useState(false);
  const [mappingStep, setMappingStep] = useState("footprint"); // "footprint" | "entrance" | "confirm"
  const [editingCenter, setEditingCenter] = useState(null);
  const [footprintPoints, setFootprintPoints] = useState([]);
  const [entrancePoints, setEntrancePoints] = useState([]);
  const [mappingTool, setMappingTool] = useState("draw"); // "draw" | "pan"
  const [mapZoom, setMapZoom] = useState(12);
  const [savingMap, setSavingMap] = useState(false);

  // Room Mapping flow state
  const [isPlacingRoom, setIsPlacingRoom] = useState(false);
  const [placingRoom, setPlacingRoom] = useState(null);
  const [remainingUnmappedRooms, setRemainingUnmappedRooms] = useState([]);
  const [initialUnmappedCount, setInitialUnmappedCount] = useState(0);

  // Room Marker hover & selection sync
  const [hoveredRoomId, setHoveredRoomId] = useState(null);
  const [selectedRoomId, setSelectedRoomId] = useState(null);

  // Track selected room object across both current center and all loaded rooms
  const selectedRoom = useMemo(() => {
    if (!selectedRoomId) return null;
    const inCenter = selectedCenterRooms.find((r) => String(r.id) === String(selectedRoomId));
    if (inCenter) return inCenter;
    if (Array.isArray(allLoadedRooms)) {
      return allLoadedRooms.find((r) => String(r.id) === String(selectedRoomId)) || null;
    }
    return null;
  }, [selectedCenterRooms, allLoadedRooms, selectedRoomId]);

  // Click on room marker or list item opens independent Room Details modal
  const handleRoomClick = useCallback((room) => {
    if (!room) return;
    setSelectedRoomId(room.id);
    setRoomModalOpen(true);
  }, []);

  const handleCloseRoomModal = useCallback(() => {
    setRoomModalOpen(false);
    setSelectedRoomId(null);
  }, []);

  // Building Details & Selection state (Independent of center card)
  const [selectedBuildingId, setSelectedBuildingId] = useState(null);
  const [selectedBuildingDetail, setSelectedBuildingDetail] = useState(null);
  const [buildingModalOpen, setBuildingModalOpen] = useState(false);
  const [redrawingBuildingId, setRedrawingBuildingId] = useState(null);
  const [mobileSheetSnap, setMobileSheetSnap] = useState("half");

  const [newBuildingPoints, setNewBuildingPoints] = useState([]);
  const [isDrawingBuilding, setIsDrawingBuilding] = useState(false);
  const [isSavingBuilding, setIsSavingBuilding] = useState(false);

  // Building edit mode toolbar state
  const [buildingEditOriginalPoints, setBuildingEditOriginalPoints] = useState([]);
  const [buildingEditUndoStack, setBuildingEditUndoStack] = useState([]);
  const [buildingEditBoundaryError, setBuildingEditBoundaryError] = useState(null);
  const [isRedrawingBuildingFromScratch, setIsRedrawingBuildingFromScratch] = useState(false);
  const [isFullView, setIsFullView] = useState(false);

  // Center redraw state
  const [redrawingCenterId, setRedrawingCenterId] = useState(null);
  const [centerEditOriginalPoints, setCenterEditOriginalPoints] = useState([]);
  const [centerEditOriginalEntrances, setCenterEditOriginalEntrances] = useState([]);

  const handleBuildingClick = useCallback((building) => {
    if (!building) return;
    const buildingId = building.properties?.id ?? building.id;
    if (buildingId == null) return;
    setSelectedBuildingId(buildingId);
    const centroid = getPolygonCentroid(building.geometry);
    if (centroid) setMapFocusLocation(centroid);
    setBuildingModalOpen(true);
  }, []);

  const handleCloseBuildingModal = useCallback(() => {
    setBuildingModalOpen(false);
    setSelectedBuildingId(null);
  }, []);

  // Send building setup through the Evacuation Centers workflow.
  const startAddBuildingFlowForCenter = useCallback((center) => {
    navigateToCenterStructure(center);
  }, [navigateToCenterStructure]);

  const handleDoubleTapFinish = useCallback(() => {
    if (isDrawingBuilding && redrawingBuildingId && isRedrawingBuildingFromScratch) {
      if (newBuildingPoints.length >= 3) {
        const centerPoints = selectedCenter?.geometry ? polygonToPoints(selectedCenter.geometry) : [];
        if (centerPoints.length >= 3 && !isBuildingInsideCenter(newBuildingPoints, centerPoints, true)) {
          showPlacementToast("Building must stay inside the evacuation center boundary.");
          return;
        }
        setIsRedrawingBuildingFromScratch(false);
      } else {
        showPlacementToast("Click at least 3 corners before finishing.");
      }
    }
  }, [isDrawingBuilding, redrawingBuildingId, isRedrawingBuildingFromScratch, newBuildingPoints, selectedCenter]);

  const handleBasemapBuildingClick = useCallback((pts) => {
    const centerPoints = selectedCenter?.geometry ? polygonToPoints(selectedCenter.geometry) : [];
    if (centerPoints.length >= 3 && !isBuildingInsideCenter(pts, centerPoints, true)) {
      showPlacementToast("Building must stay inside the evacuation center boundary.");
      return;
    }
    if (isDrawingBuilding && redrawingBuildingId && (isRedrawingBuildingFromScratch || newBuildingPoints.length === 0)) {
      setNewBuildingPoints(pts);
      setIsRedrawingBuildingFromScratch(false);
      showPlacementToast("Basemap outline selected.");
    }
  }, [isDrawingBuilding, redrawingBuildingId, isRedrawingBuildingFromScratch, newBuildingPoints.length, selectedCenter]);

  const handleCancelDrawingBuilding = () => {
    setIsDrawingBuilding(false);
    setRedrawingBuildingId(null);
    setIsRedrawingBuildingFromScratch(false);
    setSelectedBuildingDetail(null);
    setSelectedBuildingId(null);
    setNewBuildingPoints([]);
    setBuildingEditOriginalPoints([]);
    setBuildingEditUndoStack([]);
    setBuildingEditBoundaryError(null);
    setPanelSubView("details");
    setPanelCollapsed(false);
    setCenterModalOpen(Boolean(selectedCenter));
    if (isMobile && selectedCenter) {
      setMobileCentersSheetOpen(true);
    }

    if (deepLinkedBuildingId) {
      const nextSearch = new URLSearchParams(window.location.search);
      nextSearch.delete("building");
      nextSearch.delete("mode");
      const query = nextSearch.toString();
      navigate(`${window.location.pathname}${query ? `?${query}` : ""}`, {
        replace: true,
      });
    }
  };

  // Save building outline in edit mode (redrawingBuildingId is set)
  const handleSaveBuildingOutline = useCallback(async () => {
    if (!redrawingBuildingId || newBuildingPoints.length < 3) return;

    // Validate building is inside center boundary
    const centerPoints = selectedCenter?.geometry ? polygonToPoints(selectedCenter.geometry) : [];
    const { valid, invalidPoints } = validateBuildingInsideCenter(newBuildingPoints, centerPoints);

    if (!valid) {
      setBuildingEditBoundaryError(
        invalidPoints.length > 0
          ? `Keep the building inside the center boundary. ${invalidPoints.length} vertex${invalidPoints.length !== 1 ? "es" : ""} outside.`
          : "Keep the building completely inside the evacuation center boundary."
      );
      return;
    }
    setBuildingEditBoundaryError(null);

    const coords = newBuildingPoints.map((p) => [Number(p.lng), Number(p.lat)]);
    const first = coords[0];
    const last = coords[coords.length - 1];
    if (first[0] !== last[0] || first[1] !== last[1]) {
      coords.push([first[0], first[1]]);
    }

    setIsSavingBuilding(true);
    try {
      await api.updateBuilding(redrawingBuildingId, { coordinates: coords });
      await invalidateEvacuationQueries(queryClient);
      await refetchBuildings();
      // Set selectedCenter from refetched centers list by id (never from response copy)
      const bldId = redrawingBuildingId;
      const centerId = selectedCenter?.properties?.id ?? selectedCenter?.id;
      setIsDrawingBuilding(false);
      setRedrawingBuildingId(null);
      setIsRedrawingBuildingFromScratch(false);
      setSelectedBuildingDetail(null);
      setSelectedBuildingId(bldId);
      setNewBuildingPoints([]);
      setBuildingEditOriginalPoints([]);
      setBuildingEditUndoStack([]);
      setBuildingEditBoundaryError(null);
      setPanelSubView("details");
      setPanelCollapsed(false);
      setCenterModalOpen(centerId != null);
      if (isMobile && centerId != null) {
        setMobileCentersSheetOpen(true);
      }
      // Set selectedCenter from refetched centers list by id (never from response copy)
      const selCenterId = selectedCenter?.id ?? selectedCenter?.properties?.id;
      if (selCenterId) {
        const refetchedCenters = queryClient.getQueryData(queryKeys.evacuationCenters(true));
        if (refetchedCenters?.features) {
          const match = refetchedCenters.features.find((c) => {
            const cid = c.properties?.id ?? c.id;
            return String(cid) === String(selCenterId);
          });
          if (match) setSelectedCenter(match);
        }
      }
      const nextSearch = new URLSearchParams(window.location.search);
      nextSearch.delete("building");
      nextSearch.delete("mode");
      const query = nextSearch.toString();
      navigate(`${window.location.pathname}${query ? `?${query}` : ""}`, {
        replace: true,
      });
    } catch (err) {
      console.error("Failed to save building outline:", err);
      await appAlert(err.message || "Failed to save building outline.", {
        title: "Save Outline Failed",
        tone: "danger",
      });
    } finally {
      setIsSavingBuilding(false);
    }
  }, [redrawingBuildingId, newBuildingPoints, selectedCenter, queryClient, refetchBuildings, navigate, isMobile]);

  // Undo last vertex change
  const handleUndoBuildingEdit = useCallback(() => {
    if (buildingEditUndoStack.length > 0) {
      const previousPoints = buildingEditUndoStack[buildingEditUndoStack.length - 1];
      setNewBuildingPoints(previousPoints);
      setBuildingEditUndoStack((prev) => prev.slice(0, -1));
      setBuildingEditBoundaryError(null);
      if (previousPoints.length >= 3) {
        setIsRedrawingBuildingFromScratch(false);
      }
    }
  }, [buildingEditUndoStack]);

  // Reset to original saved outline
  const handleResetBuildingEdit = useCallback(() => {
    if (buildingEditOriginalPoints.length > 0) {
      setNewBuildingPoints(buildingEditOriginalPoints);
      setBuildingEditUndoStack([]);
      setBuildingEditBoundaryError(null);
      setIsRedrawingBuildingFromScratch(false);
    }
  }, [buildingEditOriginalPoints]);

  // Redraw from scratch - clear all points
  const handleRedrawBuildingEdit = useCallback(() => {
    // Push current state to undo stack before clearing
    if (newBuildingPoints.length > 0) {
      setBuildingEditUndoStack((prev) => [...prev, newBuildingPoints]);
    }
    setNewBuildingPoints([]);
    setBuildingEditBoundaryError(null);
    setIsRedrawingBuildingFromScratch(true);
  }, [newBuildingPoints]);

  // Handler for building vertex handle changes during edit mode
  const handleEditingBuildingPointsChange = useCallback((newPoints, isFinal) => {
    // Push to undo stack when drag is finalized
    if (isFinal) {
      setBuildingEditUndoStack((prev) => [...prev, newBuildingPoints]);
    }
    setBuildingEditBoundaryError(null);
    setNewBuildingPoints(newPoints);
  }, [newBuildingPoints]);

  const handleMapBackgroundClick = useCallback(() => {
    if (roomModalOpen) {
      handleCloseRoomModal();
    }
  }, [roomModalOpen, handleCloseRoomModal]);

  // Placement flow toast message (e.g. Entrance must be on outline)
  const showPlacementToast = (msg) => {
    setPlacementToast(msg);
    setTimeout(() => {
      setPlacementToast(null);
    }, 2500);
  };
  const [placementToast, setPlacementToast] = useState(null);

  // Success Notice with "Back to center" button
  const [saveNotice, setSaveNotice] = useState(null);

  // Track if deep link center & mode=place have been initialized
  const handledModePlaceKeyRef = useRef("");

  // Handle escape key to close dialogs, cancel map editing, or close the bottom sheet.
  useEffect(() => {
    function handleKeyDown(e) {
      if (e.key === "Escape") {
        if (roomModalOpen) {
          handleCloseRoomModal();
          return;
        }
        if (buildingModalOpen) {
          handleCloseBuildingModal();
          return;
        }
        if (centerModalOpen) {
          handleCloseCenterModal();
          return;
        }
        if (isDrawingBuilding) {
          setIsDrawingBuilding(false);
          setRedrawingBuildingId(null);
          setIsRedrawingBuildingFromScratch(false);
          setSelectedBuildingDetail(null);
          setSelectedBuildingId(null);
          setNewBuildingPoints([]);
          return;
        }
        if (isPlacingRoom) {
          handleCancelPlacement();
          return;
        }
        if (panelSubView === "map_rooms") {
          setPanelSubView("details");
          return;
        }
        if (bottomSheetOpen) {
          setBottomSheetOpen(false);
          return;
        }
      }
    }
    window.addEventListener("keydown", handleKeyDown);
    return () => window.removeEventListener("keydown", handleKeyDown);
  }, [
    bottomSheetOpen,
    isPlacingRoom,
    isDrawingBuilding,
    panelSubView,
    roomModalOpen,
    buildingModalOpen,
    centerModalOpen,
    handleCloseRoomModal,
    handleCloseBuildingModal,
    handleCloseCenterModal,
  ]);

  // Mapbox Geocoding for "Places" search group (limited to PH near Sogod, Southern Leyte)
  useEffect(() => {
    const q = searchQuery.trim();
    if (q.length < 2) {
      setGeocodingResults([]);
      setGeocodingLoading(false);
      return;
    }

    const timer = setTimeout(async () => {
      setGeocodingLoading(true);
      try {
        const token = import.meta.env.VITE_MAPBOX_TOKEN;
        if (!token) return;
        const url = `https://api.mapbox.com/geocoding/v5/mapbox.places/${encodeURIComponent(
          q
        )}.json?country=ph&proximity=124.996,10.435&limit=4&access_token=${token}`;
        const res = await fetch(url);
        if (res.ok) {
          const data = await res.json();
          setGeocodingResults(data.features || []);
        } else {
          setGeocodingResults([]);
        }
      } catch (err) {
        console.warn("Places geocoding search failed:", err);
        setGeocodingResults([]);
      } finally {
        setGeocodingLoading(false);
      }
    }, 280);

    return () => clearTimeout(timer);
  }, [searchQuery]);

  // Check and flag problem entrances in admin map console
  useEffect(() => {
    api.getProblemEntrances()
      .then((res) => {
        const problems = res?.problem_entrances || [];
        problems.forEach((p) => {
          console.warn(
            `[Entrance Warning] Center "${p.center_name}" ${p.entrance_name}: ${p.warning} (Coordinates: [${p.latitude}, ${p.longitude}], Nearest road: ${p.nearest_road})`
          );
        });
      })
      .catch((err) => {
        console.warn("Could not check problem entrances:", err);
      });
  }, []);

  // Deep Link Handling: <route>?center=<id>&building=<id>&mode=<place|redraw|link_rooms>
  const handledBuildingDeepLinkRef = useRef(null);
  const handledBuildingCenterFocusRef = useRef(null);
  useEffect(() => {
    if (!deepLinkedCenterId) {
      handledBuildingCenterFocusRef.current = null;
      return;
    }
    if (!centers?.features) return;

    const match = centers.features.find((c) => {
      const id = c.properties?.id ?? c.id;
      return String(id) === String(deepLinkedCenterId);
    });

    if (match) {
      setSelectedCenter(match);
      setPanelCollapsed(false);
      if (isMobile) {
        setMobileCentersSheetOpen(true);
      }

      const coords = getCenterCoordinates(match);
      const centerFocusKey = String(deepLinkedCenterId);
      const isBuildingMapMode = ["place_building", "remap", "redraw"].includes(initialMode);
      if (isBuildingMapMode) {
        // The building deep link already focuses the map on the building.
        // Keep that view when saving clears the mode/building query params.
        handledBuildingCenterFocusRef.current = centerFocusKey;
      } else if (coords && handledBuildingCenterFocusRef.current !== centerFocusKey) {
        handledBuildingCenterFocusRef.current = centerFocusKey;
        setMapFocusLocation({
          ...coords,
          zoom: 17,
        });
      }

      const modeKey = `${deepLinkedCenterId}_${initialMode}`;

      // Read mode=place once and start the placement flow
      if (initialMode === "place" && handledModePlaceKeyRef.current !== modeKey) {
        handledModePlaceKeyRef.current = modeKey;
        startPlacementFlow(match);

        // Remove mode=place from URL once read
        const nextSearch = new URLSearchParams(window.location.search);
        nextSearch.delete("mode");
        const query = nextSearch.toString();
        navigate(`${window.location.pathname}${query ? `?${query}` : ""}`, {
          replace: true,
        });
      } else if (
        (initialMode === "link_rooms" || initialMode === "add_building") &&
        handledModePlaceKeyRef.current !== modeKey
      ) {
        handledModePlaceKeyRef.current = modeKey;
        startAddBuildingFlowForCenter(match);

        const nextSearch = new URLSearchParams(window.location.search);
        nextSearch.delete("mode");
        const query = nextSearch.toString();
        navigate(`${window.location.pathname}${query ? `?${query}` : ""}`, {
          replace: true,
        });
      }
    }
  }, [centers, deepLinkedCenterId, initialMode, navigate, isMobile]);

  useEffect(() => {
    if (!deepLinkedBuildingId) {
      handledBuildingDeepLinkRef.current = null;
      return;
    }
    const buildingDeepLinkKey = `${deepLinkedBuildingId}:${initialMode || "view"}`;
    if (handledBuildingDeepLinkRef.current === buildingDeepLinkKey) return;
    if (!buildingsGeoJSON?.features?.length) return;

    const matchedBuilding = buildingsGeoJSON.features.find((b) => {
      const bId = b.properties?.id ?? b.id;
      return String(bId) === String(deepLinkedBuildingId);
    });
    if (!matchedBuilding) return;

    handledBuildingDeepLinkRef.current = buildingDeepLinkKey;
    const bId = matchedBuilding.properties?.id ?? matchedBuilding.id;
    setSelectedBuildingId(bId);
    setPanelCollapsed(false);
    if (isMobile) {
      setMobileCentersSheetOpen(true);
    }

    const centroid = getPolygonCentroid(matchedBuilding.geometry);
    if (centroid) {
      setMapFocusLocation(centroid);
    } else if (selectedCenter) {
      const centerCoords = getCenterCoordinates(selectedCenter);
      if (centerCoords) {
        setMapFocusLocation({
          ...centerCoords,
          zoom: 18,
          noPin: true,
          requestedAt: Date.now(),
        });
      }
    }

    if (["redraw", "remap", "place_building", "place"].includes(initialMode)) {
      setSelectedBuildingDetail(matchedBuilding);
      const bOrigPoints = polygonToPoints(matchedBuilding.geometry);
      setBuildingEditOriginalPoints(bOrigPoints.length >= 3 ? bOrigPoints : []);
      setBuildingEditUndoStack([]);
      setIsRedrawingBuildingFromScratch(bOrigPoints.length < 3);
      setPanelSubView("details");
      setRedrawingBuildingId(bId);
      setIsDrawingBuilding(true);
      // Initialize with existing polygon points so vertex handles appear for editing
      setNewBuildingPoints(bOrigPoints.length >= 3 ? bOrigPoints : []);
    } else {
      setSelectedBuildingDetail(null);
      setBuildingModalOpen(true);
    }
  }, [deepLinkedBuildingId, buildingsGeoJSON, initialMode, isMobile, selectedCenter]);

  function formatHazardType(rawType) {
    if (!rawType) return "Hazard";
    const cleaned = String(rawType).trim();
    return cleaned
      .split(/[\s_-]+/)
      .map((w) => w.charAt(0).toUpperCase() + w.slice(1).toLowerCase())
      .join(" ");
  }

  function formatBarangayLabel(rawBrgy) {
    if (!rawBrgy) return "";
    const cleaned = String(rawBrgy).trim();
    if (!cleaned) return "";
    if (/^(brgy\.?|barangay)\s+/i.test(cleaned)) {
      return cleaned.replace(/^(brgy\.?|barangay)\s+/i, "Brgy. ");
    }
    return `Brgy. ${cleaned}`;
  }

  // Reverse geocode deep-linked coordinates to obtain the barangay automatically
  useEffect(() => {
    if (!deepLinkedLat || !deepLinkedLng) {
      setGeoBarangay("");
      return;
    }
    const lat = Number(deepLinkedLat);
    const lng = Number(deepLinkedLng);
    const token = import.meta.env.VITE_MAPBOX_TOKEN;
    if (!Number.isFinite(lat) || !Number.isFinite(lng) || !token) return;

    let cancelled = false;
    const url = `https://api.mapbox.com/search/geocode/v6/reverse?longitude=${lng}&latitude=${lat}&types=locality,neighborhood,place&access_token=${encodeURIComponent(
      token
    )}`;

    fetch(url)
      .then((res) => (res.ok ? res.json() : Promise.reject()))
      .then((data) => {
        if (cancelled) return;
        const properties = data.features?.[0]?.properties;
        const context = properties?.context || {};
        const resolved =
          context.neighborhood?.name ||
          context.locality?.name ||
          context.place?.name ||
          properties?.name ||
          "";
        if (resolved) {
          setGeoBarangay(resolved);
        }
      })
      .catch(() => { });

    return () => {
      cancelled = true;
    };
  }, [deepLinkedLat, deepLinkedLng]);

  // Deep Link Handling: <route>?lat=<lat>&lng=<lng>&hazard=<id> or ?lat=<lat>&lng=<lng>&rescue=<id>
  // Only show incident marker for Hazard Reports/Rescue Alerts with explicit incident param
  useEffect(() => {
    if (deepLinkedLat && deepLinkedLng && (deepLinkedHazardId || deepLinkedRescueId)) {
      const lat = Number(deepLinkedLat);
      const lng = Number(deepLinkedLng);
      if (Number.isFinite(lat) && Number.isFinite(lng)) {
        let label = "Incident Location";
        let hasLiveIcon = false;

        if (deepLinkedHazardId) {
          const hazardStatus = String(
            matchedHazardReport?.status || deepLinkedStatus || ""
          ).toLowerCase();
          hasLiveIcon = hazardStatus === "pending" || hazardStatus === "validated";

          const rawType =
            deepLinkedType ||
            matchedHazardReport?.report_type ||
            matchedHazardReport?.hazard_type ||
            matchedHazardReport?.type ||
            matchedHazardZone?.properties?.hazard_type ||
            matchedHazardZone?.properties?.name ||
            "";

          const rawBarangay =
            deepLinkedBarangay ||
            matchedHazardReport?.barangay ||
            matchedHazardReport?.barangay_name ||
            matchedHazardZone?.properties?.barangay ||
            matchedHazardZone?.properties?.barangay_name ||
            geoBarangay ||
            "";

          const typeName = rawType ? formatHazardType(rawType) : "Hazard";

          if (rawBarangay) {
            label = `${typeName} • ${formatBarangayLabel(rawBarangay)}`;
          } else if (rawType) {
            label = `${typeName} Report`;
          } else {
            label = "Reported Hazard";
          }
        } else if (deepLinkedRescueId) {
          const rescueStatus = String(
            matchedRescueRequest?.status || deepLinkedStatus || ""
          ).toLowerCase();
          hasLiveIcon =
            activeRescueRequests.some((r) => String(r.id) === String(deepLinkedRescueId)) ||
            ["pending", "open", "acknowledged", "responding"].includes(rescueStatus);

          const rescueBarangay = deepLinkedBarangay || geoBarangay || "";
          if (rescueBarangay) {
            label = `Rescue Request • ${formatBarangayLabel(rescueBarangay)}`;
          } else {
            label = "Rescue Request";
          }
        }

        setMapFocusLocation({
          latitude: lat,
          longitude: lng,
          zoom: 16,
          hazardId: deepLinkedHazardId,
          rescueId: deepLinkedRescueId,
          report: matchedHazardReport || null,
          rescue: matchedRescueRequest || null,
          label,
          noPin: hasLiveIcon,
          highlight: deepLinkedHighlight,
          requestedAt: Date.now(),
        });
      }
    } else if (!deepLinkedHazardId && !deepLinkedRescueId) {
      // Clear incident marker when no hazard/rescue param (e.g. user selects a center)
      setMapFocusLocation(null);
    }
  }, [
    deepLinkedLat,
    deepLinkedLng,
    deepLinkedHazardId,
    deepLinkedRescueId,
    deepLinkedHighlight,
    deepLinkedType,
    deepLinkedBarangay,
    deepLinkedStatus,
    matchedHazardReport,
    matchedRescueRequest,
    activeRescueRequests,
    matchedHazardZone,
    geoBarangay,
  ]);

  // Start placement flow for a center
  function startPlacementFlow(center) {
    if (!center) return;
    const props = center.properties || center;
    const centerId = props.id || center.id;
    setEditingCenter(center);
    setSelectedCenter(center);
    const originalPoints = polygonToPoints(center.geometry);
    setCenterEditOriginalPoints(originalPoints);

    const existingEntrances = Array.isArray(props.entrances)
      ? props.entrances
        .map((e) => ({
          lat: Number(e.lat ?? e.latitude),
          lng: Number(e.lng ?? e.longitude),
        }))
        .filter((e) => Number.isFinite(e.lat) && Number.isFinite(e.lng))
      : [];
    setEntrancePoints(existingEntrances);
    setCenterEditOriginalEntrances(existingEntrances);

    // If center already has a polygon, load it and open directly in Step 3 (Edit)
    if (originalPoints.length >= 3) {
      setFootprintPoints(originalPoints);
      setRedrawingCenterId(centerId);
      setMappingStep("edit");
    } else {
      setFootprintPoints([]);
      setRedrawingCenterId(null);
      setMappingStep("footprint");
    }
    setIsMapping(true);
    setSaveNotice(null);
    setPlacementToast(null);
    if (bottomSheetOpen) {
      setBottomSheetOpen(false);
    }
  }

  // Start placement for a specific room (or next unmapped)
  function handleStartPlacement(room, unmappedList = []) {
    if (!room) return;
    setPlacingRoom(room);
    setRemainingUnmappedRooms(unmappedList);
    setInitialUnmappedCount(unmappedList.length);
    setIsPlacingRoom(true);
    if (isMobile) {
      setBottomSheetOpen(false);
    } else {
      setPanelCollapsed(false);
    }
  }

  function handleCancelPlacement() {
    setIsPlacingRoom(false);
    setPlacingRoom(null);
    setRemainingUnmappedRooms([]);
  }

  function handleDonePlacement() {
    setIsPlacingRoom(false);
    setPlacingRoom(null);
    setRemainingUnmappedRooms([]);
  }

  function handleSkipRoom() {
    if (!isPlacingRoom || !placingRoom) return;

    const nextRemaining = remainingUnmappedRooms.filter(
      (r) => r.id !== placingRoom.id
    );
    setRemainingUnmappedRooms(nextRemaining);

    if (nextRemaining.length > 0) {
      setPlacingRoom(nextRemaining[0]);
      showPlacementToast(`Skipped ${placingRoom.room_number}.`);
    } else {
      setIsPlacingRoom(false);
      setPlacingRoom(null);
      setSaveNotice({
        type: "room",
        message: "No more unmapped rooms.",
        centerId: selectedCenter?.properties?.id || selectedCenter?.id,
      });
    }
  }

  async function handleMapClickForRoom(latlng) {
    if (!isPlacingRoom || !placingRoom) return;

    try {
      await api.updateRoomLocation(placingRoom.id, {
        latitude: latlng.lat,
        longitude: latlng.lng,
      });

      await invalidateEvacuationQueries(queryClient);
      showPlacementToast(`Room "${placingRoom.room_number}" mapped.`);

      const nextRemaining = remainingUnmappedRooms.filter(
        (r) => r.id !== placingRoom.id
      );
      setRemainingUnmappedRooms(nextRemaining);

      if (nextRemaining.length > 0) {
        setPlacingRoom(nextRemaining[0]);
      } else {
        setIsPlacingRoom(false);
        setPlacingRoom(null);
        setSaveNotice({
          type: "room",
          message: "All rooms are mapped.",
          centerId: selectedCenter?.properties?.id || selectedCenter?.id,
        });
      }
    } catch (err) {
      console.error("Failed to map room location:", err);
      showPlacementToast(err.message || "Failed to save room location.");
    }
  }

  async function handleRemoveLocation(room) {
    if (!room) return;
    const confirmed = await appConfirm(
      `Remove map location for "${room.room_number}"? The room will become unmapped.`,
      {
        title: `Unmap Room ${room.room_number}?`,
        confirmText: "Remove Location",
        danger: true,
      }
    );
    if (!confirmed) return;

    try {
      await api.updateRoomLocation(room.id, {
        latitude: null,
        longitude: null,
      });
      await invalidateEvacuationQueries(queryClient);
      showPlacementToast(`Location removed for "${room.room_number}".`);
    } catch (err) {
      console.error("Failed to remove room location:", err);
      await appAlert(err.message || "Failed to remove room location.", {
        title: "Could Not Remove Location",
        tone: "danger",
      });
    }
  }

  // Cancel placement flow without saving
  function cancelPlacementFlow() {
    setIsMapping(false);
    setMappingStep("footprint");
    setEditingCenter(null);
    setFootprintPoints([]);
    // Restore original entrances if they were filtered during step transition
    if (centerEditOriginalEntrances.length > 0) {
      setEntrancePoints(centerEditOriginalEntrances);
      setCenterEditOriginalEntrances([]);
    } else {
      setEntrancePoints([]);
    }
    setMappingTool("draw");
    setSavingMap(false);
    setPlacementToast(null);
    // Restore center outline if we were redrawing
    if (redrawingCenterId) {


      setRedrawingCenterId(null);
      setCenterEditOriginalPoints([]);
    }
  }

  // Handle step change with entrance filtering when moving from footprint to entrance or edit to confirm
  const handleStepChange = useCallback((nextStep) => {
    if (
      (nextStep === "entrance" && mappingStep === "footprint") ||
      (nextStep === "confirm" && mappingStep === "edit")
    ) {
      const savedEntrances = entrancePoints;
      if (centerEditOriginalEntrances.length === 0 && savedEntrances.length > 0) {
        setCenterEditOriginalEntrances(savedEntrances);
      }
      const footprint = footprintPoints;
      let removedCount = 0;
      // Re-snap each entrance onto the (possibly edited) outline; drop ones now > 15 m away
      const filtered = [];
      savedEntrances.forEach((ent) => {
        const snapped = snapLngLatToPolygonEdge(
          { lng: ent.lng ?? ent.longitude, lat: ent.lat ?? ent.latitude },
          footprint,
          15
        );
        if (!snapped) {
          removedCount++;
          return;
        }
        filtered.push({ ...ent, lng: snapped.lng, lat: snapped.lat });
      });
      setEntrancePoints(filtered);
      if (nextStep === "confirm" && filtered.length === 0) {
        showPlacementToast("Center outline moved. Please place at least one entrance on the new outline.");
        setMappingStep("entrance");
        return;
      }
      if (removedCount > 0) {
        showPlacementToast(removedCount + " entrance(s) removed: outside the new outline.");
      }
    }
    setMappingStep(nextStep);
  }, [mappingStep, footprintPoints, entrancePoints, centerEditOriginalEntrances.length, showPlacementToast]);

  // Save placement flow (outline + entrances)
  async function handleSaveMapPlacement() {
    if (!editingCenter) return;
    const centerId = editingCenter.properties?.id || editingCenter.id;
    if (!centerId) return;

    if (footprintPoints.length < 3) {
      await appAlert("Failed to save map placement. Please ensure footprint has at least 3 points.", {
        title: "Incomplete Outline",
        tone: "warning",
      });
      return;
    }

    setSavingMap(true);
    let savedCenterFeature = null;

    try {
      const payload = {
        polygon: footprintPoints.map((pt) => ({
          lat: Number(pt.lat),
          lng: Number(pt.lng),
        })),
        entrances: entrancePoints.map((p) => ({
          lat: Number(p.lat),
          lng: Number(p.lng),
        })),
      };

      savedCenterFeature = await api.updateEvacuationCenter(centerId, payload);
    } catch (err) {
      console.error("Failed to save mapping placement:", err);
      const serverMessage =
        err?.response?.data?.error ||
        err?.response?.data?.message ||
        err?.message;

      if (serverMessage) {
        await appAlert(serverMessage, { title: "Save Failed", tone: "danger" });
      } else if (footprintPoints.length < 3) {
        await appAlert(
          "Failed to save map placement. Please ensure footprint has at least 3 points.",
          { title: "Incomplete Outline", tone: "warning" }
        );
      } else {
        await appAlert("Failed to save map placement. Please try again.", {
          title: "Save Failed",
          tone: "danger",
        });
      }
      setSavingMap(false);
      return;
    }

    // Refresh centers and buildings after a successful save
    try {
      await invalidateEvacuationQueries(queryClient);
      await refetchBuildings();
    } catch (refreshErr) {
      console.warn("Failed to refresh queries after successful save:", refreshErr);
    }

    const updatedName =
      editingCenter.properties?.name || editingCenter.name || "Center";
    const resetBuildingsCount = Number(
      savedCenterFeature?.properties?.reset_buildings_count || 0
    );

    if (redrawingCenterId) {
      setRedrawingCenterId(null);
      setCenterEditOriginalPoints([]);
    }

    setIsMapping(false);
    setEditingCenter(null);
    setPanelCollapsed(false);
    // Set selectedCenter from refetched centers list by id (or saved feature)
    const refetchedCenters = queryClient.getQueryData(queryKeys.evacuationCenters(true));
    let matchedCenter = savedCenterFeature || null;
    if (refetchedCenters?.features) {
      const match = refetchedCenters.features.find((c) => {
        const cid = c.properties?.id ?? c.id;
        return String(cid) === String(centerId);
      });
      if (match) matchedCenter = match;
    }
    if (matchedCenter) {
      setSelectedCenter({ ...matchedCenter, _focusAt: Date.now() });
    }
    setFootprintPoints([]);
    setEntrancePoints([]);
    setCenterEditOriginalEntrances([]);
    setMappingStep("footprint");
    setPlacementToast(null);
    setSavingMap(false);

    if (resetBuildingsCount > 0) {
      setCenterModalOpen(true);
      setSaveNotice({
        centerId,
        message: `Updated outline for ${updatedName}. Please remap its ${resetBuildingsCount} ${resetBuildingsCount === 1 ? "building" : "buildings"
          } inside the new boundary.`,
      });
    } else {
      setSaveNotice({
        centerId,
        message: `Saved outline and entrances for ${updatedName}`,
      });
    }
  }

  // Select a center: ease map to center and open Center details modal over the map
  function handleSelectCenter(center) {
    if (!center) return;
    if (typeof document !== "undefined" && document.activeElement) {
      centerModalTriggerRef.current = document.activeElement;
    }
    setSelectedCenter({ ...center, _focusAt: Date.now() });
    setCenterModalOpen(true);
    if (isMobile) {
      setMobileCentersSheetOpen(false);
    }
  }

  // Selecting a place from geocoding search flies map to zoom 16
  function handleSelectPlace(feature) {
    if (!feature?.center) return;
    const [lng, lat] = feature.center;
    setMapFocusLocation({
      latitude: lat,
      longitude: lng,
      zoom: 16,
      noPin: true,
      requestedAt: Date.now(),
    });
    if (isMobile) {
      setBottomSheetOpen(false);
    }
  }



  // Sidebar navigation handler
  function handleTabChange(nextTab) {
    if (nextTab === "map") return;
    if (nextTab === "dashboard") {
      navigate("/dashboard");
      return;
    }
    if (nextTab === "profile") {
      navigate("/profile");
      return;
    }
    const path = isAdmin ? "/admin" : "/lgu";
    navigate(`${path}?tab=${encodeURIComponent(nextTab)}`);
  }

  function handleNotificationSelect(notification) {
    const path = isAdmin ? "/admin" : "/lgu";
    let tab = "rescue";
    if (notification.resource_type === "hazard_report") {
      tab = "reports";
    } else if (
      notification.resource_type === "resident_registration" ||
      notification.resource_type === "resident_account"
    ) {
      tab = "registrations";
    } else if (notification.resource_type === "resident_feedback") {
      tab = "feedback";
    }
    const params = new URLSearchParams({
      tab,
      notificationId: String(notification.id),
      resourceType: String(notification.resource_type || ""),
      resourceId: String(notification.resource_id ?? ""),
    });
    navigate(`${path}?${params.toString()}`);
  }

  // List calculations
  const allCentersList = useMemo(() => {
    return centers?.features || [];
  }, [centers]);

  const mappedCount = useMemo(() => {
    return allCentersList.filter(isCenterMapped).length;
  }, [allCentersList]);

  const unmappedCount = allCentersList.length - mappedCount;

  const filteredCenters = useMemo(() => {
    return allCentersList.filter((center) => {
      const props = center.properties || center;
      const mapped = isCenterMapped(center);

      if (filter === "mapped" && !mapped) return false;
      if (filter === "not-mapped" && mapped) return false;

      if (!searchQuery.trim()) return true;
      const q = searchQuery.toLowerCase().trim();
      const name = String(props.name || "").toLowerCase();
      const address = String(props.address || "").toLowerCase();
      const barangays = (props.barangays || [])
        .map((b) => String(b.name || "").toLowerCase())
        .join(" ");
      return name.includes(q) || address.includes(q) || barangays.includes(q);
    });
  }, [allCentersList, filter, searchQuery]);

  // Scrollable centers list refs & sync
  const listWindowRef = useRef(null);
  const lastSelectedCenterIdRef = useRef(null);

  // Reset scroll to top when search query or filter tab changes
  useEffect(() => {
    if (listWindowRef.current) {
      listWindowRef.current.scrollTop = 0;
    }
  }, [searchQuery, filter]);

  // Scroll selected card into view when selection changes from outside (e.g., map click or deep link)
  useEffect(() => {
    if (!selectedCenter) {
      lastSelectedCenterIdRef.current = null;
      return;
    }
    const currentSelectedId = String(
      selectedCenter.properties?.id ?? selectedCenter.id ?? ""
    );
    if (!currentSelectedId || currentSelectedId === lastSelectedCenterIdRef.current) {
      return;
    }
    lastSelectedCenterIdRef.current = currentSelectedId;
    const container = listWindowRef.current;
    if (!container) return;
    const cardEl = container.querySelector(
      `[data-center-id="${CSS.escape ? CSS.escape(currentSelectedId) : currentSelectedId}"]`
    );
    if (cardEl && typeof cardEl.scrollIntoView === "function") {
      const prefersReduced =
        typeof window !== "undefined" &&
        window.matchMedia?.("(prefers-reduced-motion: reduce)").matches;
      cardEl.scrollIntoView({
        block: "nearest",
        behavior: prefersReduced ? "auto" : "smooth",
      });
    }
  }, [selectedCenter, filteredCenters]);

  // Render Center Card in scrollable list
  function renderCenterItem(center) {
    const props = center.properties || center;
    const centerId = props.id ?? center.id;
    const mapped = isCenterMapped(center);
    const isSelected =
      selectedCenter &&
      String(selectedCenter.properties?.id ?? selectedCenter.id) ===
        String(centerId);
    const active = Boolean(props.is_active);
    const roomCount =
      roomsCountByCenterId[centerId] ??
      props.total_rooms ??
      props.room_count ??
      0;
    const capacity = Number(props.capacity || 0);
    const occupied = Number(props.occupied || 0);

    // Show at most 2 barangays, then "+N"
    let barangayText = "Sogod";
    const brgyList = props.barangays || props.barangay_breakdown || [];
    if (brgyList.length > 0) {
      const names = brgyList.map((b) => displayEntityName(b.name || b));
      if (names.length <= 2) {
        barangayText = names.join(", ");
      } else {
        barangayText = `${names.slice(0, 2).join(", ")} +${names.length - 2}`;
      }
    } else if (props.barangay_name || props.address) {
      barangayText = displayEntityName(props.barangay_name || props.address);
    }

    const centerType = props.center_type || "campus";
    const isVenueOrHouse = resolveCenterStructureMode(props) !== "buildings_and_rooms";
    const typeNames = {
      campus: "Campus",
      single_venue: "Single venue",
      private_property: "Private property",
    };
    const typeText =
      typeNames[centerType] ||
      centerType.replace(/_/g, " ").replace(/\b\w/g, (c) => c.toUpperCase());

    const bldStats = buildingStatsByCenterId[centerId] || {
      total: Number(props.building_count || 0),
      mapped: Number(props.mapped_building_count || 0),
      unmapped: Number(props.unmapped_building_count || 0),
    };
    const unmappedBldgCount = !isVenueOrHouse ? bldStats.unmapped : 0;
    const totalBldgCount = !isVenueOrHouse ? bldStats.total : 0;

    const row2Parts = [barangayText, typeText];
    row2Parts.push(`${roomCount} ${roomCount === 1 ? "room" : "rooms"}`);
    const row2Text = row2Parts.join(" · ");

    const statusVariant = !mapped
      ? "not-mapped"
      : active
        ? "active"
        : "inactive";

    const centerName = props.name || "Evacuation Center";

    return (
      <article
        key={centerId}
        data-center-id={String(centerId)}
        className={`admin-map-center-card ${isSelected ? "is-selected" : ""} ${unmappedBldgCount > 0 ? "has-unmapped-buildings" : ""}`}
      >
        <button
          type="button"
          className="admin-map-center-card__select"
          onClick={() => handleSelectCenter(center)}
          aria-pressed={Boolean(isSelected)}
        >
          <div className="admin-map-center-card__header">
            <span className="admin-map-center-card__name">{centerName}</span>
            <StatusPill variant={statusVariant} className="admin-map-center-card__status" />
          </div>

          <div className="admin-map-center-card__meta">{row2Text}</div>

          <div className="admin-map-center-card__occupancy">
            <div className="admin-map-center-card__occ-row">
              <div className="admin-map-center-card__occ-text">
                <strong>{occupied}</strong> / {capacity} evacuees
              </div>
              {mapped && !isVenueOrHouse && totalBldgCount > 0 && (
                unmappedBldgCount > 0 ? (
                  <span
                    className="admin-map-center-card__bldg-pill is-unmapped"
                    title={`${bldStats.mapped} of ${totalBldgCount} ${totalBldgCount === 1 ? "building" : "buildings"} mapped`}
                  >
                    <span className="admin-map-center-card__bldg-dot" aria-hidden="true" />
                    {unmappedBldgCount} {unmappedBldgCount === 1 ? "bldg unmapped" : "bldgs unmapped"}
                  </span>
                ) : (
                  <span className="admin-map-center-card__bldg-mapped">
                    {bldStats.mapped}/{totalBldgCount} {totalBldgCount === 1 ? "bldg" : "bldgs"}
                  </span>
                )
              )}
            </div>
            <ProgressBar
              value={occupied}
              max={capacity}
              size={5}
              ariaLabel={`${centerName} occupancy: ${occupied} of ${capacity} evacuees`}
            />
          </div>
        </button>

        <div className={`admin-map-center-card__actions ${isVenueOrHouse ? "is-single-action" : ""}`}>
          <button
            type="button"
            className={`admin-map-btn-secondary-outline ${!mapped ? "is-primary-solid" : ""}`}
            onClick={() => {
              handleCloseCenterModal?.();
              startPlacementFlow(center);
            }}
            title={
              mapped
                ? `Edit polygon for ${centerName}`
                : `Place ${centerName} on map`
            }
          >
            {mapped ? (
              <Pencil size={13} strokeWidth={2} aria-hidden="true" />
            ) : (
              <MapPin size={13} strokeWidth={2} aria-hidden="true" />
            )}
            <span>{mapped ? "Edit polygon" : "Place on map"}</span>
          </button>
          {!isVenueOrHouse && (
            <button
              type="button"
              className={`admin-map-btn-secondary-outline ${mapped ? "is-primary-soft" : "is-disabled"}`}
              onClick={() => {
                if (mapped) {
                  startAddBuildingFlowForCenter(center);
                }
              }}
              title={
                mapped
                  ? `Add building to ${centerName}`
                  : "Place the center on the map first"
              }
              disabled={!mapped}
            >
              <Plus size={13} strokeWidth={2.25} aria-hidden="true" />
              <span>Add building</span>
            </button>
          )}
        </div>
      </article>
    );
  }

  // Detail View when a center is selected
  function renderDetailView() {
    if (!selectedCenter) return null;
    const props = selectedCenter.properties || selectedCenter || {};
    const centerId = props.id ?? selectedCenter.id;
    const active = Boolean(props.is_active);
    const mapped = isCenterMapped(selectedCenter);
    const capacity = Number(props.capacity || 0);
    const occupied = Number(props.occupied || 0);
    const assigned = Number(props.assigned ?? props.total_assigned ?? 0);
    const assignedPct = capacity > 0 ? Math.min(100, Math.round((assigned / capacity) * 100)) : 0;
    const isCenterFullyAssigned = capacity > 0 && assigned >= capacity;
    const occ = getOccupancyStatus(occupied, capacity);
    const barangays = props.barangays || props.barangay_breakdown || [];
    const contactNumber = props.contact_number || props.contact || null;
    const basePath = isAdmin ? "/admin" : "/lgu";

    return (
      <div className="admin-map-detail-view">
        <div className="admin-map-detail-top-row">
          <button
            type="button"
            className="admin-map-back-btn"
            onClick={() => setSelectedCenter(null)}
            aria-label="Back to centers list"
          >
            <FontAwesomeIcon icon={faChevronLeft} />
            <span>Back</span>
          </button>
          {!isMobile && (
            <button
              type="button"
              className="admin-map-panel-collapse-btn"
              onClick={() => setPanelCollapsed(true)}
              title="Collapse panel"
              aria-label="Collapse center card"
            >
              <FontAwesomeIcon icon={faChevronLeft} />
            </button>
          )}
          {isMobile && (
            <button
              type="button"
              className="admin-map-sheet-close"
              onClick={() => setBottomSheetOpen(false)}
              aria-label="Close bottom sheet"
            >
              <FontAwesomeIcon icon={faXmark} />
            </button>
          )}
        </div>

        <div className="admin-map-detail-title-row">
          <h2 className="admin-map-detail-name">
            {props.name || "Evacuation Center"}
          </h2>
          <span
            className={`admin-map-detail-badge ${active ? "is-active" : "is-inactive"
              }`}
          >
            {active ? "Active" : "Inactive"}
          </span>
        </div>

        <div className="admin-map-detail-section">
          <div className="admin-map-detail-label">
            Barangays: {barangays.length}
          </div>
          <div className="admin-map-detail-barangays-text">
            {barangays.length > 0
              ? barangays.map((b) => displayEntityName(b.name || b)).join(", ")
              : "No barangays assigned"}
          </div>
        </div>

        <div className="admin-map-detail-section">
          <div className="admin-map-detail-occ-header">
            <span className="admin-map-detail-label">Occupancy</span>
            <span className="admin-map-detail-occ-count">
              {occupied} of {capacity} here · {assigned} assigned
            </span>
          </div>
          <div
            className="admin-map-slim-progress-track"
            aria-hidden="true"
            style={{ position: "relative" }}
          >
            {assignedPct > 0 && (
              <div
                style={{
                  position: "absolute",
                  top: 0,
                  left: 0,
                  height: "100%",
                  width: `${assignedPct}%`,
                  backgroundColor: "#94a3b8",
                  opacity: 0.45,
                  borderRadius: "999px",
                }}
              />
            )}
            <div
              className="admin-map-slim-progress-fill"
              style={{
                position: "relative",
                zIndex: 2,
                width: `${occ.percent}%`,
                backgroundColor: occ.color,
              }}
            />
          </div>
          <div className="admin-map-detail-occ-sub">
            <span style={{ color: occ.color, fontWeight: 600 }}>
              {occ.percent}% ({occ.statusText})
              {isCenterFullyAssigned ? " · Fully assigned" : ""}
            </span>
            <span className="admin-map-detail-muted-text">
              {occ.spacesLeftText}
            </span>
          </div>
        </div>

        <div className="admin-map-detail-section">
          <div className="admin-map-detail-label">Contact number</div>
          <div className="admin-map-detail-contact-text">
            {contactNumber || "None provided"}
          </div>
        </div>

        <div className="admin-map-detail-actions">
          {!mapped ? (
            <>
              <button
                type="button"
                className="admin-map-btn admin-map-btn-primary"
                onClick={() => startPlacementFlow(selectedCenter)}
              >
                <FontAwesomeIcon icon={faDrawPolygon} />
                <span>Place on map</span>
              </button>
              <button
                type="button"
                className="admin-map-btn-link"
                onClick={() => {
                  navigate(`${basePath}/evacuation-centers/${centerId}`);
                }}
              >
                <FontAwesomeIcon icon={faArrowUpRightFromSquare} />
                <span>View details</span>
              </button>
              {canManageRooms && resolveCenterStructureMode(props) === "buildings_and_rooms" && (
                <>
                  <button
                    type="button"
                    className="admin-map-btn admin-map-btn-secondary"
                    disabled={!active || !mapped}
                    title={
                      !active
                        ? "Activate this center to map rooms."
                        : !mapped
                          ? "Place the center outline first."
                          : `Map rooms for ${props.name || "center"}`
                    }
                    onClick={() => {
                      setPanelSubView("map_rooms");
                      if (isMobile) {
                        setBottomSheetOpen(true);
                      }
                    }}
                  >
                    <FontAwesomeIcon icon={faLocationDot} />
                    <span>
                      Map rooms (
                      {selectedCenterMappedRooms.length} of {selectedCenterRooms.length} mapped)
                    </span>
                  </button>
                  <button
                    type="button"
                    className="admin-map-btn admin-map-btn-secondary"
                    onClick={() => {
                      navigate(
                        `${basePath}/evacuation-centers/${centerId}?tab=structure`
                      );
                    }}
                  >
                    <FontAwesomeIcon icon={faDoorOpen} />
                    <span>Manage rooms</span>
                  </button>
                </>
              )}
            </>
          ) : (
            <>
              <button
                type="button"
                className="admin-map-btn admin-map-btn-primary"
                onClick={() => {
                  navigate(`${basePath}/evacuation-centers/${centerId}`);
                }}
              >
                <FontAwesomeIcon icon={faArrowUpRightFromSquare} />
                <span>View details</span>
              </button>
              {canManageRooms && resolveCenterStructureMode(props) === "buildings_and_rooms" && (
                <>
                  <button
                    type="button"
                    className="admin-map-btn admin-map-btn-secondary"
                    disabled={!active || !mapped}
                    title={
                      !active
                        ? "Activate this center to map rooms."
                        : !mapped
                          ? "Place the center outline first."
                          : `Map rooms for ${props.name || "center"}`
                    }
                    onClick={() => {
                      setPanelSubView("map_rooms");
                      if (isMobile) {
                        setBottomSheetOpen(true);
                      }
                    }}
                  >
                    <FontAwesomeIcon icon={faLocationDot} />
                    <span>
                      Map rooms (
                      {selectedCenterMappedRooms.length} of {selectedCenterRooms.length} mapped)
                    </span>
                  </button>
                  <button
                    type="button"
                    className="admin-map-btn admin-map-btn-secondary"
                    onClick={() => {
                      navigate(
                        `${basePath}/evacuation-centers/${centerId}?tab=structure`
                      );
                    }}
                  >
                    <FontAwesomeIcon icon={faDoorOpen} />
                    <span>Manage rooms</span>
                  </button>
                </>
              )}
              <button
                type="button"
                className="admin-map-btn admin-map-btn-secondary"
                onClick={() => startPlacementFlow(selectedCenter)}
              >
                <FontAwesomeIcon icon={faDrawPolygon} />
                <span>Edit outline</span>
              </button>
            </>
          )}
        </div>
      </div>
    );
  }

  // Map Rooms View rendered directly inside the side panel or mobile sheet
  function renderMapRoomsView() {
    if (!selectedCenter) return null;
    const props = selectedCenter.properties || selectedCenter || {};

    const activeRooms = selectedCenterRooms.filter((r) => r.is_active !== false);
    const unmappedRooms = activeRooms
      .filter((r) => r.latitude == null || r.longitude == null)
      .sort(naturalCompare);
    const mappedRooms = activeRooms
      .filter((r) => r.latitude != null && r.longitude != null)
      .sort(naturalCompare);
    const sortedRooms = [...unmappedRooms, ...mappedRooms];

    const totalCount = sortedRooms.length;
    const mappedCount = mappedRooms.length;
    const progressPct = totalCount > 0 ? Math.round((mappedCount / totalCount) * 100) : 0;
    const nextUnmappedRoom = unmappedRooms[0];



    return (
      <div className="admin-map-rooms-panel-view">
        {/* FIXED HEADER */}
        <header className="admin-map-rooms-panel-header">
          <div className="admin-map-rooms-header-top">
            <button
              type="button"
              className="admin-map-back-link"
              onClick={() => {
                setPanelSubView("details");
                setSelectedBuildingId(null);
                setSelectedBuildingDetail(null);
              }}
              aria-label="Back to center details"
            >
              <FontAwesomeIcon icon={faChevronLeft} />
              <span>Back</span>
            </button>

            <div style={{ display: "flex", alignItems: "center", gap: 6, marginLeft: "auto" }}>
              {!isMobile ? (
                <button
                  type="button"
                  className="admin-map-panel-collapse-trigger"
                  onClick={() => setPanelCollapsed(true)}
                  title="Collapse panel"
                  aria-label="Collapse map rooms panel"
                >
                  <FontAwesomeIcon icon={faChevronLeft} />
                </button>
              ) : (
                <button
                  type="button"
                  className="admin-map-panel-collapse-trigger"
                  onClick={() => setBottomSheetOpen(false)}
                  aria-label="Close bottom sheet"
                >
                  <FontAwesomeIcon icon={faXmark} />
                </button>
              )}
            </div>
          </div>

          <div className="admin-map-rooms-title-group">
            <h2>Place Room Points</h2>
            <div className="admin-map-rooms-center-name">
              {props.name || "Evacuation Center"}
            </div>
          </div>

          {/* Progress Line (Only shown in advanced room points mode) */}
          <div className="admin-map-progress-box">
              <div className="admin-map-progress-label">
                <span>{mappedCount} of {totalCount} rooms placed</span>
                <span>{progressPct}%</span>
              </div>
              <div className="admin-map-progress-track">
                <div
                  className="admin-map-progress-fill"
                  style={{ width: `${progressPct}%` }}
                />
              </div>
          </div>
        </header>

        {/* SINGLE SCROLLING BODY */}
        <div className="admin-map-rooms-scroll-body">
          <>
              {nextUnmappedRoom ? (
                <button
                  type="button"
                  className="admin-map-btn admin-map-btn-primary admin-map-rooms-start-btn"
                  onClick={() => handleStartPlacement(nextUnmappedRoom, unmappedRooms)}
                >
                  <FontAwesomeIcon icon={faPlay} />
                  <span>
                    Start with next unmapped ({nextUnmappedRoom.room_number})
                  </span>
                </button>
              ) : totalCount > 0 ? (
                <div className="admin-map-rooms-all-mapped-banner">
                  <FontAwesomeIcon icon={faCheck} className="text-green-600" />
                  <span>All {totalCount} rooms are mapped on the outline.</span>
                </div>
              ) : (
                <div className="admin-map-rooms-empty-banner">
                  <FontAwesomeIcon icon={faDoorOpen} />
                  <span>No rooms registered yet for this center.</span>
                </div>
              )}

              <div role="list" aria-label="Rooms list" style={{ display: "flex", flexDirection: "column", gap: "8px" }}>
                {sortedRooms.map((room) => {
                  const isMapped = room.latitude != null && room.longitude != null;
                  const isCurrent = isPlacingRoom && placingRoom?.id === room.id;
                  const isHovered = hoveredRoomId != null && String(hoveredRoomId) === String(room.id);
                  const isSelected = selectedRoomId != null && String(selectedRoomId) === String(room.id);

                  return (
                    <div
                      key={room.id}
                      id={`admin-room-row-${room.id}`}
                      className={`admin-map-room-row ${isMapped ? "is-mapped" : "is-unmapped"
                        } ${isCurrent ? "is-current-placing" : ""} ${isHovered ? "is-hovered-room" : ""
                        } ${isSelected ? "is-selected-room" : ""}`}
                      role="listitem"
                      onMouseEnter={() => setHoveredRoomId(room.id)}
                      onMouseLeave={() => setHoveredRoomId(null)}
                      onClick={() => {
                        handleRoomClick(room);
                      }}
                    >
                      <div className="admin-map-room-info">
                        <div className="admin-map-room-title-line">
                          <span className="admin-map-room-number">
                            {room.room_number || "Unnamed Room"}
                          </span>
                          {room.capacity ? (
                            <span className="admin-map-room-capacity">
                              {room.family_slots ?? 5} slots · {room.people_spaces ?? room.capacity} spaces
                            </span>
                          ) : null}
                        </div>
                        <div className="admin-map-room-badge-line">
                          {isMapped ? (
                            <span className="admin-map-room-badge is-mapped">
                              <FontAwesomeIcon icon={faCheck} /> Mapped
                            </span>
                          ) : (
                            <span className="admin-map-room-badge is-unmapped">
                              Not mapped
                            </span>
                          )}
                        </div>
                      </div>

                      <div className="admin-map-room-actions">
                        {!isMapped ? (
                          <button
                            type="button"
                            className="admin-map-room-action-btn admin-map-room-place-btn"
                            onClick={() => handleStartPlacement(room, unmappedRooms)}
                            title={`Place ${room.room_number} on map`}
                          >
                            <FontAwesomeIcon icon={faLocationDot} />
                            <span>Place</span>
                          </button>
                        ) : (
                          <>
                            <button
                              type="button"
                              className="admin-map-room-action-btn admin-map-room-place-btn"
                              onClick={() => handleStartPlacement(room, [room])}
                              title={`Move ${room.room_number} on map`}
                            >
                              <FontAwesomeIcon icon={faArrowsUpDownLeftRight} />
                              <span>Place</span>
                            </button>
                            <button
                              type="button"
                              className="admin-map-room-action-btn admin-map-room-remove-btn"
                              onClick={() => handleRemoveLocation(room)}
                              title={`Remove map location for ${room.room_number}`}
                              aria-label={`Remove location for ${room.room_number}`}
                            >
                              <FontAwesomeIcon icon={faTrashCan} />
                            </button>
                          </>
                        )}
                      </div>
                    </div>
                  );
                })}
              </div>
          </>
        </div>

      </div>
    );
  }

  // Common Header Controls (Search + Segmented Control) used inside Fixed Header
  function renderPanelHeaderControls(compactOnly = false) {
    return (
      <>
        {!compactOnly && (
          <div className="admin-map-search-wrap">
            <Search size={15} strokeWidth={2} className="admin-map-search-icon" aria-hidden="true" />
            <input
              type="text"
              value={searchQuery}
              onChange={(e) => setSearchQuery(e.target.value)}
              placeholder="Search center, barangay or place..."
              className="admin-map-search-input"
              aria-label="Search evacuation centers or places"
            />
            {searchQuery && (
              <button
                type="button"
                className="admin-map-search-clear"
                onClick={() => setSearchQuery("")}
                aria-label="Clear search query"
              >
                <X size={14} strokeWidth={2} aria-hidden="true" />
              </button>
            )}
          </div>
        )}

        <SegmentedControl
          size="sm"
          className="admin-map-centers-segmented"
          ariaLabel="Filter centers by mapping status"
          value={filter}
          onChange={setFilter}
          options={[
            { value: "all", label: "All", count: allCentersList.length },
            { value: "mapped", label: "Mapped", count: mappedCount },
            { value: "not-mapped", label: "Not mapped", count: unmappedCount },
          ]}
        />

        {unmappedBuildingsSummary.totalUnmappedBuildings > 0 && (
          <div className="admin-map-unmapped-banner" role="status">
            <AlertTriangle size={14} strokeWidth={2.2} className="admin-map-unmapped-banner__icon" aria-hidden="true" />
            <span>
              {unmappedBuildingsSummary.totalUnmappedBuildings} unmapped{" "}
              {unmappedBuildingsSummary.totalUnmappedBuildings === 1 ? "building" : "buildings"}{" "}
              across {unmappedBuildingsSummary.centersWithUnmappedBuildings}{" "}
              {unmappedBuildingsSummary.centersWithUnmappedBuildings === 1 ? "center" : "centers"}
            </span>
          </div>
        )}
      </>
    );
  }

  // Scrollable list of center cards with skeleton loading, empty, and error states
  function renderPanelContent() {
    if (centersQuery.isLoading) {
      return (
        <div
          className="admin-map-centers-list"
          role="region"
          aria-label="Evacuation centers"
          aria-busy="true"
        >
          {[0, 1, 2, 3].map((idx) => (
            <div key={idx} className="admin-map-skeleton-card" aria-hidden="true">
              <div className="admin-map-skeleton-row">
                <div className="admin-map-skeleton-line admin-map-skeleton-line--title" />
                <div className="admin-map-skeleton-pill" />
              </div>
              <div className="admin-map-skeleton-line admin-map-skeleton-line--meta" />
              <div className="admin-map-skeleton-line admin-map-skeleton-line--bar" />
              <div className="admin-map-skeleton-actions">
                <div className="admin-map-skeleton-btn" />
                <div className="admin-map-skeleton-btn" />
              </div>
            </div>
          ))}
        </div>
      );
    }

    if (centersQuery.isError) {
      return (
        <div className="admin-map-centers-list" role="region" aria-label="Evacuation centers">
          <div className="admin-map-panel-state is-error" role="alert">
            <AlertCircle size={22} strokeWidth={2} className="admin-map-panel-state__icon" aria-hidden="true" />
            <p className="admin-map-panel-state__title">Failed to load evacuation centers.</p>
            <p className="admin-map-panel-state__desc">
              Check your connection and try again.
            </p>
            <button
              type="button"
              className="admin-map-btn-secondary-outline"
              onClick={() => centersQuery.refetch()}
            >
              Retry
            </button>
          </div>
        </div>
      );
    }

    const hasCenters = filteredCenters.length > 0;
    const hasActiveFilters = Boolean(searchQuery.trim()) || filter !== "all";

    return (
      <div
        ref={listWindowRef}
        className="admin-map-centers-list"
        role="region"
        aria-label="Evacuation centers"
      >
        {hasCenters ? (
          filteredCenters.map(renderCenterItem)
        ) : (
          <div className="admin-map-panel-state">
            <Building2 size={22} strokeWidth={1.75} className="admin-map-panel-state__icon" aria-hidden="true" />
            <p className="admin-map-panel-state__title">
              {hasActiveFilters ? "No centers match your filters" : "No evacuation centers yet"}
            </p>
            <p className="admin-map-panel-state__desc">
              {hasActiveFilters
                ? "Try adjusting your search or switching tabs."
                : "Add an evacuation center to get started."}
            </p>
            {hasActiveFilters && (
              <button
                type="button"
                className="admin-map-btn-secondary-outline"
                onClick={() => {
                  setSearchQuery("");
                  setFilter("all");
                }}
              >
                Clear filters
              </button>
            )}
          </div>
        )}
      </div>
    );
  }

  // Center Detail Overlay Panel next to the Centers panel (no modal backdrop)
  function renderCenterDetailsModal() {
    if (
      !centerModalOpen ||
      !selectedCenter ||
      isMapping ||
      (isDrawingBuilding && redrawingBuildingId)
    ) {
      return null;
    }
    const props = selectedCenter.properties || selectedCenter || {};
    const centerId = props.id ?? selectedCenter.id;
    const active = Boolean(props.is_active);
    const mapped = isCenterMapped(selectedCenter);
    const capacity = Number(props.capacity || 0);
    const occupied = Number(props.occupied || 0);
    const assigned = Number(props.assigned ?? props.total_assigned ?? 0);
    const barangays = props.barangays || props.barangay_breakdown || [];
    const barangayText =
      barangays.length > 0
        ? barangays.map((b) => displayEntityName(b.name || b)).join(", ")
        : displayEntityName(props.barangay_name || props.address) ||
          "Sogod, Southern Leyte";
    const addressText = displayEntityName(props.address);

    const isVenueOrHouse = Boolean(
      props.center_type && props.center_type !== "campus"
    );
    const showShelterAndFamilies = isVenueOrHouse || !mapped;
    const spaceLeft = Math.max(0, capacity - occupied);
    const centerFamilies =
      selectedCenterDetailsQuery.data?.assigned_families ||
      selectedCenterDetailsQuery.data?.families ||
      [];
    const isOwner = props.center_type === "private_property" && props.owner_name;

    const centerType = props.center_type || "campus";
    const typeConfig = {
      campus: { label: "Campus", Icon: Building2 },
      private_property: { label: "Private Property", Icon: Home },
      single_venue: { label: "Single Venue", Icon: Landmark },
    };
    const typeInfo = typeConfig[centerType] || typeConfig.campus;
    const TypeIcon = typeInfo.Icon;
    const centerName = props.name || "Evacuation Center";

    return (
      <MapOverlayPanel
        as="aside"
        ref={centerModalDialogRef}
        tabIndex={-1}
        role="region"
        aria-label={`${centerName} details`}
        className={`admin-map-detail-panel ${isMobile ? "is-mobile" : ""}`}
      >
        <div className="admin-map-detail-sheet-handle" aria-hidden="true">
          <span />
        </div>
        {/* Fixed Top Section: Header, 3 Stat Boxes, Action Row */}
        <div
          className={`admin-map-detail-top ${centerPanelScrolled ? "is-scrolled" : ""}`}
        >
          {/* Header */}
          <div className="admin-map-detail-header">
            <div className="admin-map-detail-header-main">
              <div className="admin-map-detail-title-row">
                <h3 className="admin-map-detail-title">{centerName}</h3>
                <StatusPill variant={active ? "active" : "inactive"} />
                <span className="admin-map-detail-type-chip">
                  <TypeIcon size={12} strokeWidth={2} aria-hidden="true" />
                  <span>{typeInfo.label}</span>
                </span>
              </div>
              <p className="admin-map-detail-meta" title={barangayText}>
                {barangayText}
                {addressText && addressText !== barangayText
                  ? ` · ${addressText}`
                  : ""}
                {isOwner ? ` · Owner: ${props.owner_name}` : ""}
              </p>
            </div>

            <button
              type="button"
              className="admin-map-detail-close-btn"
              onClick={handleCloseCenterModal}
              aria-label="Close"
              title="Close"
            >
              <X size={16} strokeWidth={2} aria-hidden="true" />
            </button>
          </div>

          {/* 3 Stat Boxes in a Row */}
          <div className="admin-map-detail-stats">
            <div className="admin-map-detail-stat">
              <div
                className={`admin-map-detail-stat__val is-boundary ${mapped ? "is-mapped" : "is-unmapped"}`}
              >
                {mapped ? (
                  <MapPin size={14} strokeWidth={2.25} aria-hidden="true" />
                ) : (
                  <AlertCircle size={14} strokeWidth={2.25} aria-hidden="true" />
                )}
                <span>{mapped ? "Mapped" : "Unmapped"}</span>
              </div>
              <span className="admin-map-detail-stat__label">Boundary</span>
            </div>

            <div className="admin-map-detail-stat">
              <div className="admin-map-detail-stat__val">
                <strong>{occupied}</strong>
                {capacity > 0 && <span>of {capacity}</span>}
              </div>
              <span className="admin-map-detail-stat__label">here</span>
            </div>

            <div className="admin-map-detail-stat">
              <div className="admin-map-detail-stat__val">
                <strong>{assigned}</strong>
                {capacity > 0 && <span>of {capacity}</span>}
              </div>
              <span className="admin-map-detail-stat__label">assigned</span>
            </div>
          </div>

          {/* Action Row (34px secondary buttons) */}
          <div className="admin-map-detail-actions">
            <button
              type="button"
              className="admin-map-btn-secondary-outline"
              onClick={() => {
                handleCloseCenterModal();
                startPlacementFlow(selectedCenter);
              }}
            >
              {mapped ? (
                <Pencil size={13} strokeWidth={2} aria-hidden="true" />
              ) : (
                <MapPin size={13} strokeWidth={2} aria-hidden="true" />
              )}
              <span>{mapped ? "Edit polygon" : "Place on map"}</span>
            </button>

            {!isVenueOrHouse && mapped && (
              <button
                type="button"
                className="admin-map-btn-secondary-outline"
                onClick={() => {
                  handleCloseCenterModal();
                  startAddBuildingFlowForCenter(selectedCenter);
                }}
              >
                <Plus size={13} strokeWidth={2.25} aria-hidden="true" />
                <span>Add building</span>
              </button>
            )}

            <Link
              to={`${basePath}/evacuation-centers/${centerId}`}
              className="admin-map-btn-secondary-outline"
            >
              <ExternalLink size={13} strokeWidth={2} aria-hidden="true" />
              <span>Details</span>
            </Link>
          </div>
        </div>

        {/* Scrollable Body */}
        <div
          className="admin-map-detail-body"
          onScroll={(e) => setCenterPanelScrolled(e.currentTarget.scrollTop > 4)}
        >
          {!isVenueOrHouse && (
            <section
              className="admin-map-detail-section"
              aria-label="Center buildings"
            >
              <div className="admin-map-detail-section-header">
                <h4 className="admin-map-detail-section-title">Buildings</h4>
                <span className="admin-map-detail-section-hint">
                  {centerBuildings.length} {centerBuildings.length === 1 ? "building" : "buildings"}
                </span>
              </div>
              {buildingsLoading ? (
                <div
                  className="admin-map-detail-buildings-list"
                  aria-busy="true"
                  aria-label="Loading buildings"
                >
                  {[0, 1].map((index) => (
                    <div
                      key={index}
                      className="admin-map-skeleton-card"
                      aria-hidden="true"
                    >
                      <div className="admin-map-skeleton-row">
                        <div className="admin-map-skeleton-line admin-map-skeleton-line--title" />
                        <div className="admin-map-skeleton-pill" />
                      </div>
                      <div className="admin-map-skeleton-line admin-map-skeleton-line--meta" />
                      <div className="admin-map-skeleton-line admin-map-skeleton-line--bar" />
                    </div>
                  ))}
                </div>
              ) : centerBuildings.length === 0 ? (
                <div className="admin-map-detail-empty-dashed">
                  <p className="admin-map-detail-empty-text">
                    No buildings have been added to this center yet.
                  </p>
                </div>
              ) : (
                <div className="admin-map-detail-buildings-list" role="list">
                  {centerBuildings.map((building) => {
                    const buildingProps = building.properties || {};
                    const buildingId = buildingProps.id ?? building.id;
                    const buildingName = buildingProps.name || "Building";
                    const roomCount = Number(
                      buildingProps.room_count ??
                        selectedCenterRooms.filter(
                          (room) =>
                            String(room.building_id) === String(buildingId)
                        ).length
                    );
                    const capacity = Number(buildingProps.capacity || 0);
                    const occupied = Number(buildingProps.occupied || 0);
                    const assigned = Number(buildingProps.assigned ?? 0);
                    const occupancyPercent =
                      capacity > 0
                        ? Math.min(100, Math.round((occupied / capacity) * 100))
                        : 0;
                    const isBuildingMapped = Boolean(
                      building.geometry?.coordinates?.length ||
                        buildingProps.is_mapped
                    );
                    let statusVariant = "available";
                    let statusLabel = "Available";

                    if (!isBuildingMapped) {
                      statusVariant = "unmapped";
                      statusLabel = "Not mapped";
                    } else if (capacity === 0) {
                      statusVariant = "neutral";
                      statusLabel = "No data";
                    } else if (occupied >= capacity) {
                      statusVariant = "full";
                      statusLabel = "Full";
                    } else if (assigned >= capacity) {
                      statusVariant = "fully-assigned";
                      statusLabel = "Fully assigned";
                    } else if (occupancyPercent >= 80) {
                      statusVariant = "almost-full";
                      statusLabel = "Almost full";
                    }

                    const isSelectedBuilding =
                      selectedBuildingId != null &&
                      String(selectedBuildingId) === String(buildingId);

                    return (
                      <article
                        key={buildingId}
                        role="listitem"
                        className={`admin-map-building-card ${isSelectedBuilding ? "is-selected" : ""}`}
                      >
                        <button
                          type="button"
                          className="admin-map-building-card__select"
                          onClick={() => handleBuildingClick(building)}
                          aria-pressed={isSelectedBuilding}
                        >
                          <div className="admin-map-building-card__main">
                            <div
                              className="admin-map-building-card__icon"
                              aria-hidden="true"
                            >
                              <Building2 size={18} strokeWidth={2} />
                            </div>
                            <div className="admin-map-building-card__info">
                              <span className="admin-map-building-card__name">
                                {buildingName}
                              </span>
                              <span className="admin-map-building-card__sub">
                                {roomCount > 0
                                  ? `${occupied} of ${capacity} here · ${assigned} assigned`
                                  : "No rooms linked yet"}
                              </span>
                            </div>
                            <div className="admin-map-building-card__right">
                              <span className="admin-map-building-card__rooms">
                                <span>
                                  {roomCount} {roomCount === 1 ? "room" : "rooms"}
                                </span>
                                <ChevronRight
                                  size={14}
                                  strokeWidth={2}
                                  aria-hidden="true"
                                />
                              </span>
                              <StatusPill
                                variant={statusVariant}
                                label={statusLabel}
                              />
                            </div>
                          </div>
                          <div className="admin-map-building-card__bar-row">
                            <ProgressBar
                              value={occupied}
                              max={capacity}
                              size={8}
                              ariaLabel={`${buildingName} occupancy: ${occupancyPercent}%`}
                            />
                            <span className="admin-map-building-card__pct">
                              {occupancyPercent}%
                            </span>
                          </div>
                        </button>
                        <div className="admin-map-building-card__footer">
                          <button
                            type="button"
                            className="admin-map-btn-secondary-outline"
                            onClick={() => {
                              const centerId =
                                buildingProps.evacuation_center_id ?? selectedCenterId;
                              if (buildingId == null || centerId == null) return;
                              const mode = isBuildingMapped
                                ? "remap"
                                : "place_building";
                              navigate(
                                `${basePath}/map?center=${encodeURIComponent(centerId)}&building=${encodeURIComponent(buildingId)}&mode=${mode}`
                              );
                            }}
                            aria-label={`${isBuildingMapped ? "Edit map for" : "Map"} ${buildingName}`}
                          >
                            {isBuildingMapped ? (
                              <Pencil size={13} strokeWidth={2} aria-hidden="true" />
                            ) : (
                              <MapPin size={13} strokeWidth={2} aria-hidden="true" />
                            )}
                            <span>
                              {isBuildingMapped ? "Edit map" : "Map building"}
                            </span>
                          </button>
                        </div>
                      </article>
                    );
                  })}
                </div>
              )}
              <Link
                to={basePath + "/evacuation-centers/" + encodeURIComponent(centerId) + "?tab=structure"}
                className="admin-map-btn-secondary-outline"
              >
                <ExternalLink size={13} strokeWidth={2} aria-hidden="true" />
                <span>Manage buildings</span>
              </Link>
            </section>
          )}

          {/* Shelter Capacity & Assigned Families (single venue, private property, or unmapped center) */}
          {showShelterAndFamilies && (
            <section
              className="admin-map-detail-section"
              aria-label="Shelter capacity and assigned families"
            >
              <div className="admin-map-detail-section-header">
                <h4 className="admin-map-detail-section-title">
                  Shelter capacity
                </h4>
                <span className="admin-map-detail-section-hint">
                  {typeInfo.label}
                </span>
              </div>

              <div className="admin-map-shelter-card">
                <div className="admin-map-shelter-row">
                  <span className="admin-map-shelter-label">Capacity</span>
                  <strong className="admin-map-shelter-val">
                    {capacity} {capacity === 1 ? "person" : "people"}
                  </strong>
                </div>
                <div className="admin-map-shelter-row">
                  <span className="admin-map-shelter-label">
                    Space remaining
                  </span>
                  <strong
                    className={`admin-map-shelter-val ${spaceLeft > 0 ? "is-available" : "is-full"}`}
                  >
                    {spaceLeft} {spaceLeft === 1 ? "space" : "spaces"} left
                  </strong>
                </div>
                {props.building_material && (
                  <div className="admin-map-shelter-row">
                    <span className="admin-map-shelter-label">
                      Building material
                    </span>
                    <span className="admin-map-shelter-val">
                      {props.building_material}
                    </span>
                  </div>
                )}
              </div>

              {/* Assigned families */}
              <div className="admin-map-detail-section-header admin-map-detail-section-header--spaced">
                <h4 className="admin-map-detail-section-title">
                  Assigned families ({centerFamilies.length})
                </h4>
              </div>

              {selectedCenterDetailsQuery.isLoading ? (
                <div
                  className="admin-map-detail-families-list"
                  aria-busy="true"
                  aria-label="Loading assigned families"
                >
                  {[0, 1].map((idx) => (
                    <div
                      key={idx}
                      className="admin-map-skeleton-card"
                      aria-hidden="true"
                    >
                      <div className="admin-map-skeleton-line admin-map-skeleton-line--title" />
                      <div className="admin-map-skeleton-line admin-map-skeleton-line--meta" />
                    </div>
                  ))}
                </div>
              ) : selectedCenterDetailsQuery.isError ? (
                <div className="admin-map-panel-state is-error" role="alert">
                  <AlertCircle
                    size={20}
                    strokeWidth={2}
                    className="admin-map-panel-state__icon"
                    aria-hidden="true"
                  />
                  <p className="admin-map-panel-state__title">
                    Failed to load assigned families.
                  </p>
                  <button
                    type="button"
                    className="admin-map-btn-secondary-outline"
                    onClick={() => selectedCenterDetailsQuery.refetch()}
                  >
                    Retry
                  </button>
                </div>
              ) : centerFamilies.length === 0 ? (
                <div className="admin-map-detail-empty-dashed">
                  <p className="admin-map-detail-empty-text">
                    No families assigned to this shelter yet.
                  </p>
                </div>
              ) : (
                <div className="admin-map-detail-families-list">
                  {centerFamilies.map((fam) => {
                    const famId = fam.id || fam.family_id;
                    const isExpanded = Boolean(expandedCenterFamilyIds[famId]);
                    const members = fam.members || [];
                    const memCount =
                      fam.resident_count ??
                      fam.member_count ??
                      members.length ??
                      1;

                    return (
                      <div key={famId} className="admin-map-family-card">
                        <button
                          type="button"
                          className="admin-map-family-card__toggle"
                          aria-expanded={isExpanded}
                          onClick={() =>
                            setExpandedCenterFamilyIds((prev) => ({
                              ...prev,
                              [famId]: !prev[famId],
                            }))
                          }
                        >
                          <div className="admin-map-family-card__info">
                            <span className="admin-map-family-card__head">
                              {fam.head_name ||
                                fam.head_of_family ||
                                "Unnamed Family"}
                            </span>
                            <span className="admin-map-family-card__meta">
                              {fam.family_code || `FM-${famId}`} · {memCount}{" "}
                              {memCount === 1 ? "member" : "members"}
                            </span>
                          </div>
                          {isExpanded ? (
                            <ChevronUp
                              size={15}
                              strokeWidth={2}
                              className="admin-map-family-card__chevron"
                              aria-hidden="true"
                            />
                          ) : (
                            <ChevronDown
                              size={15}
                              strokeWidth={2}
                              className="admin-map-family-card__chevron"
                              aria-hidden="true"
                            />
                          )}
                        </button>

                        {isExpanded && (
                          <div className="admin-map-family-card__members">
                            {members.length === 0 ? (
                              <p className="admin-map-family-card__empty">
                                No individual member records listed.
                              </p>
                            ) : (
                              <table className="admin-map-family-table">
                                <thead>
                                  <tr>
                                    <th>Name</th>
                                    <th>Age</th>
                                    <th>Gender</th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {members.map((m, idx) => (
                                    <tr key={m.id || idx}>
                                      <td className="admin-map-family-table__name">
                                        {m.full_name ||
                                          m.name ||
                                          `${m.first_name || ""} ${m.last_name || ""}`.trim() ||
                                          "Member"}
                                      </td>
                                      <td>{m.age ?? "—"}</td>
                                      <td>{m.gender ?? "—"}</td>
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            )}
                          </div>
                        )}
                      </div>
                    );
                  })}
                </div>
              )}
            </section>
          )}
        </div>
      </MapOverlayPanel>
    );
  }

  return (
    <div className="dashboard-layout">
      {/* Admin Sidebar with "Map" tab active */}
      <Sidebar
        tab="map"
        setTab={handleTabChange}
        user={user}
        logout={logout}
        isMobile={isMobile}
        onSelectNotification={handleNotificationSelect}
      />

      <div className="dashboard-content">
        <main
          className={`admin-map-page ${panelCollapsed ? "is-panel-collapsed" : ""
            } ${isMapping ? "in-mapping-mode" : ""} ${isFullView || isDrawingBuilding || isPlacingRoom ? "is-full-view" : ""
            } ${selectedCenter ? "has-selected-center" : ""
            } mobile-snap-${mobileSheetSnap}`}
          aria-label="Admin Map View"
        >
          {/* ---------------------------------------------------------
              MAP CANVAS & PLACEMENT FLOW WORKSPACE (Fills entire area)
              --------------------------------------------------------- */}
          <div className="admin-map-canvas-wrap">
            {/* Active Center Placement Flow (Full-Screen Workspace overlay) */}
            {isMapping ? (
              <CenterPlacementFlow
                center={editingCenter}
                step={mappingStep}
                onStepChange={handleStepChange}
                footprintPoints={footprintPoints}
                onFootprintPointsChange={setFootprintPoints}
                entrancePoints={entrancePoints}
                onEntrancePointsChange={setEntrancePoints}
                mappingTool={mappingTool}
                onMappingToolChange={setMappingTool}
                mapZoom={mapZoom}
                onCancel={cancelPlacementFlow}
                onSave={handleSaveMapPlacement}
                saving={savingMap}
                onZoomIn={() => {
                  setMapFocusLocation({
                    zoom: 18,
                    requestedAt: Date.now(),
                  });
                }}
                toastMessage={placementToast}
              >
                <DashboardMap
                  centers={centers}
                  hazardZones={hazardZones}
                  selectedCenter={selectedCenter}
                  editingCenter={editingCenter}
                  mappingTool={mappingTool}
                  onMappingToolChange={setMappingTool}
                  currentZoom={mapZoom}
                  onZoomChange={setMapZoom}
                  onCenterClick={(center) => handleSelectCenter(center)}
                  focusLocation={mapFocusLocation}
                  hideInternalPanel={true}
                  hideSearch={true}
                  hideZoomControls={true}
                  drawMode={
                    mappingStep === "footprint"
                      ? "footprint"
                      : mappingStep === "entrance"
                        ? "entrance"
                        : mappingStep === "edit"
                          ? "edit"
                          : "confirm"
                  }
                  pendingFootprint={footprintPoints}
                  pendingEntrances={footprintPoints.length >= 3 ? entrancePoints : []}
                  editablePolygon={mappingStep === "edit" ? footprintPoints : null}
                  onEditablePolygonChange={
                    mappingStep === "edit"
                      ? (newPoints) => {
                        setFootprintPoints(newPoints);
                      }
                      : null
                  }
                  onCloseShape={() => {
                    if (footprintPoints.length >= 3) {
                      handleStepChange("entrance");
                    }
                  }}
                  onOutsideOutlineClick={() => {
                    showPlacementToast("Entrance must be on the outline");
                  }}
                  onOutsideSogodClick={() => {
                    showPlacementToast("Cannot map beyond the Sogod municipality boundary.");
                  }}
                  onMapClick={(latlng) => {
                    if (mappingTool === "pan") return;
                    if (sogodBoundary) {
                      const coords = sogodBoundary.features?.[0]?.geometry?.coordinates;
                      if (coords && !isPointInGeoPolygon([Number(latlng.lng), Number(latlng.lat)], coords)) {
                        showPlacementToast("Cannot map beyond the Sogod municipality boundary.");
                        return;
                      }
                    }
                    if (mappingStep === "footprint") {
                      setFootprintPoints((pts) => [...pts, latlng]);
                    } else if (mappingStep === "entrance") {
                      setEntrancePoints((pts) => [...pts, latlng]);
                    }
                  }}
                  onEntranceDrag={(index, point, isFinal) => {
                    if (!isFinal) {
                      // Update during drag for live preview
                      setEntrancePoints((pts) =>
                        pts.map((p, i) => (i === index ? point : p))
                      );
                    }
                  }}
                  buildingsGeoJSON={buildingsGeoJSON}
                  hiddenCenterId={redrawingCenterId || undefined}
                  hiddenBuildingId={redrawingBuildingId || undefined}
                  onStaffAction={staffActions}
                />
              </CenterPlacementFlow>
            ) : (
              <DashboardMap
                centers={centers}
                hazardZones={hazardZones}
                selectedCenter={selectedCenter}
                onStaffAction={staffActions}
                rescueRequests={activeRescueRequests}
                pendingHazardReports={pendingHazardReports}
                onRescueAction={rescueActions}
                topRightSlot={
                  !isDrawingBuilding && !isPlacingRoom ? (
                    <MapControlButton
                      icon={isFullView ? faDownLeftAndUpRightToCenter : faUpRightAndDownLeftFromCenter}
                      active={isFullView}
                      aria-pressed={isFullView}
                      onClick={() => setIsFullView((v) => !v)}
                      title={isFullView ? "Exit full view" : "Full view"}
                      ariaLabel={isFullView ? "Exit full view" : "Full view"}
                    />
                  ) : null
                }
                panelSubView={panelSubView}
                editingCenter={editingCenter}
                currentZoom={mapZoom}
                onZoomChange={setMapZoom}
                onCenterClick={(center) => {
                  if (isPlacingRoom || isDrawingBuilding) return;
                  handleSelectCenter(center);
                }}
                rooms={selectedCenterRooms.length > 0 ? selectedCenterRooms : (allLoadedRooms || [])}
                buildingsGeoJSON={buildingsGeoJSON}
                selectedBuildingId={selectedBuildingId}
                onBuildingClick={handleBuildingClick}
                hoveredRoomId={hoveredRoomId}
                selectedRoomId={selectedRoomId}
                onRoomClick={handleRoomClick}
                onMapBackgroundClick={handleMapBackgroundClick}
                focusLocation={mapFocusLocation}
                hideInternalPanel={true}
                hideSearch={true}
                hideZoomControls={false}
                hiddenCenterId={redrawingCenterId || undefined}
                hiddenBuildingId={redrawingBuildingId || undefined}
                drawMode={
                  isDrawingBuilding && redrawingBuildingId && !isRedrawingBuildingFromScratch && newBuildingPoints.length >= 3
                    ? "edit"
                    : isDrawingBuilding
                      ? "footprint"
                      : isPlacingRoom
                        ? "room"
                        : "none"
                }
                pendingFootprint={
                  isDrawingBuilding
                    ? newBuildingPoints
                    : (isPlacingRoom || panelSubView === "map_rooms") && selectedCenter?.geometry
                      ? polygonToPoints(selectedCenter.geometry)
                      : []
                }
                editablePolygon={
                  isDrawingBuilding && redrawingBuildingId && !isRedrawingBuildingFromScratch && newBuildingPoints.length >= 3
                    ? newBuildingPoints
                    : null
                }
                onEditablePolygonChange={
                  isDrawingBuilding && redrawingBuildingId && !isRedrawingBuildingFromScratch && newBuildingPoints.length >= 3
                    ? handleEditingBuildingPointsChange
                    : null
                }
                centerBoundaryPolygon={
                  (isDrawingBuilding || isPlacingRoom) && selectedCenter?.geometry
                    ? polygonToPoints(selectedCenter.geometry)
                    : null
                }
                // Building edit mode props
                editingBuildingId={isDrawingBuilding && redrawingBuildingId ? redrawingBuildingId : null}
                editingBuildingPoints={isDrawingBuilding && redrawingBuildingId ? newBuildingPoints : null}
                onEditingBuildingPointsChange={isDrawingBuilding && redrawingBuildingId ? handleEditingBuildingPointsChange : null}
                onOutsideOutlineClick={() => {
                  showPlacementToast(
                    isDrawingBuilding
                      ? "Building must stay inside the evacuation center boundary."
                      : "Click inside or near the outline."
                  );
                }}
                onOutsideSogodClick={() => {
                  showPlacementToast(
                    "Cannot map beyond the Sogod municipality boundary."
                  );
                }}
                onBasemapBuildingClick={handleBasemapBuildingClick}
                onDoubleTapFinish={handleDoubleTapFinish}
                onCloseShape={() => {
                  if (isDrawingBuilding && redrawingBuildingId && isRedrawingBuildingFromScratch && newBuildingPoints.length >= 3) {
                    const centerPts = selectedCenter?.geometry ? polygonToPoints(selectedCenter.geometry) : [];
                    if (centerPts.length >= 3 && !isBuildingInsideCenter(newBuildingPoints, centerPts, true)) {
                      showPlacementToast("Building must stay inside the evacuation center boundary.");
                      return;
                    }
                    setIsRedrawingBuildingFromScratch(false);
                  }
                }}
                onMapClick={(latlng) => {
                  if (sogodBoundary) {
                    const coords = sogodBoundary.features?.[0]?.geometry?.coordinates;
                    if (coords && !isPointInGeoPolygon([Number(latlng.lng), Number(latlng.lat)], coords)) {
                      showPlacementToast("Cannot map beyond the Sogod municipality boundary.");
                      return;
                    }
                  }
                  if (isPlacingRoom) {
                    handleMapClickForRoom(latlng);
                  } else if (isDrawingBuilding) {
                    // Only allow adding points by clicking when drawing a new building or redrawing from scratch
                    if (redrawingBuildingId && !isRedrawingBuildingFromScratch && newBuildingPoints.length >= 3) {
                      return;
                    }
                    const centerPts = selectedCenter?.geometry ? polygonToPoints(selectedCenter.geometry) : [];
                    if (
                      centerPts.length >= 3 &&
                      !isBuildingInsideCenter([...newBuildingPoints, latlng], centerPts, false)
                    ) {
                      showPlacementToast("Building must stay inside the evacuation center boundary.");
                      return;
                    }
                    setBuildingEditBoundaryError(null);
                    setNewBuildingPoints((pts) => [...pts, latlng]);
                  }
                }}
              />
            )}

            {/* Active Room Placement Top Bar */}
            {isPlacingRoom && placingRoom && (
              <div className="admin-map-room-placement-bar" role="status">
                <div className="admin-map-room-placement-text">
                  <FontAwesomeIcon icon={faLocationDot} />
                  <span>
                    <strong>Placing: {placingRoom.room_number}</strong>{" "}
                    {remainingUnmappedRooms.length > 0 && initialUnmappedCount > 0 ? (
                      <span className="admin-map-placement-counter">
                        ({remainingUnmappedRooms.length} of {initialUnmappedCount} left).
                      </span>
                    ) : null}{" "}
                    <span className="admin-map-placement-hint">
                      Click inside or near the center outline.
                    </span>
                  </span>
                </div>
                <div className="admin-map-room-placement-actions">
                  {remainingUnmappedRooms.length > 1 && (
                    <button
                      type="button"
                      className="admin-map-placement-btn admin-map-placement-btn-skip"
                      onClick={handleSkipRoom}
                      title="Skip this room and go to next"
                    >
                      Skip
                    </button>
                  )}
                  <button
                    type="button"
                    className="admin-map-placement-btn admin-map-placement-btn-done"
                    onClick={handleDonePlacement}
                    title="Finish mapping"
                  >
                    Done
                  </button>
                  <button
                    type="button"
                    className="admin-map-room-placement-cancel"
                    onClick={handleCancelPlacement}
                    title="Cancel placement mode (Esc)"
                  >
                    <FontAwesomeIcon icon={faXmark} /> Cancel (Esc)
                  </button>
                </div>
              </div>
            )}


            {/* Building edit toolbar (full-screen like center edit) */}
            {isDrawingBuilding && redrawingBuildingId && (
              <div className="admin-map-building-edit-bar" role="toolbar" aria-label="Building edit actions">
                <div className="admin-map-building-edit-title">
                  <FontAwesomeIcon icon={faArrowsRotate} />
                  <span>Editing {selectedBuildingDetail?.properties?.name || "Building"}</span>
                </div>
                {buildingEditBoundaryError && (
                  <div className="admin-map-building-edit-error" role="alert">
                    <FontAwesomeIcon icon={faCircleExclamation} />
                    <span>{buildingEditBoundaryError}</span>
                  </div>
                )}
                <div className="admin-map-building-edit-actions">
                  <button
                    type="button"
                    className="admin-map-building-edit-btn is-secondary"
                    onClick={handleUndoBuildingEdit}
                    disabled={buildingEditUndoStack.length === 0}
                    title="Undo last change"
                    aria-label="Undo"
                  >
                    <FontAwesomeIcon icon={faRotateLeft} />
                    <span>Undo</span>
                  </button>
                  <button
                    type="button"
                    className="admin-map-building-edit-btn is-secondary"
                    onClick={handleResetBuildingEdit}
                    disabled={buildingEditOriginalPoints.length === 0}
                    title="Reset to original outline"
                    aria-label="Reset"
                  >
                    <FontAwesomeIcon icon={faArrowLeft} />
                    <span>Reset</span>
                  </button>
                  <button
                    type="button"
                    className="admin-map-building-edit-btn is-secondary"
                    onClick={handleRedrawBuildingEdit}
                    title="Redraw from scratch"
                    aria-label="Redraw"
                  >
                    <FontAwesomeIcon icon={faTrashCan} />
                    <span>Redraw</span>
                  </button>
                  <button
                    type="button"
                    className="admin-map-building-edit-btn is-primary"
                    onClick={handleSaveBuildingOutline}
                    disabled={newBuildingPoints.length < 3 || isSavingBuilding}
                    title="Save building outline"
                    aria-label="Save"
                  >
                    <FontAwesomeIcon icon={faCheck} />
                    <span>{isSavingBuilding ? "Saving..." : "Save"}</span>
                  </button>
                  <button
                    type="button"
                    className="admin-map-building-edit-btn is-danger"
                    onClick={handleCancelDrawingBuilding}
                    disabled={isSavingBuilding}
                    title="Cancel editing"
                    aria-label="Cancel"
                  >
                    <FontAwesomeIcon icon={faXmark} />
                    <span>Cancel</span>
                  </button>
                </div>
              </div>
            )}

            {/* Room placement toast (e.g. click outside outline) */}
            {placementToast && !isMapping && (
              <div className="admin-map-floating-toast" role="alert">
                <span>{placementToast}</span>
              </div>
            )}

          </div>

          {/* Post-Save Toast with "Back to center" Button (outside canvas-wrap stacking context so it is never hidden behind the floating panel) */}
          {saveNotice && !isMapping && (
            <div className="admin-map-save-banner" role="status">
              <div className="admin-map-save-banner-text">
                <FontAwesomeIcon icon={faCheck} className="text-green-400" />
                <span>{saveNotice.message}</span>
              </div>

              <button
                type="button"
                className="btn-back"
                onClick={() => {
                  const basePath = isAdmin ? "/admin" : "/lgu";
                  navigate(
                    `${basePath}/evacuation-centers/${saveNotice.centerId}`
                  );
                }}
                title="Open this center on the Evacuation Centers page"
              >
                <FontAwesomeIcon icon={faArrowLeft} />
                <span>Back to center</span>
              </button>

              <button
                type="button"
                className="btn-dismiss"
                onClick={() => setSaveNotice(null)}
                aria-label="Dismiss notification"
                title="Dismiss notification"
              >
                <FontAwesomeIcon icon={faXmark} />
              </button>
            </div>
          )}

          {/* ---------------------------------------------------------
              DESKTOP FLOATING PANEL (360px wide, 20px margins, full height)
              --------------------------------------------------------- */}
          {!isMobile && !panelCollapsed && !isMapping && !(isDrawingBuilding && redrawingBuildingId) && (
            <MapOverlayPanel
              as="aside"
              className={`admin-map-floating-panel ${selectedCenter && panelSubView === "map_rooms" ? "is-rooms-panel" : ""}`}
              aria-label="Evacuation Centers Panel"
            >
              {selectedCenter && panelSubView === "map_rooms" ? (
                renderMapRoomsView()
              ) : (
                <>
                  <header className="admin-map-panel-header">
                    <div className="admin-map-panel-title-row">
                      <div className="admin-map-panel-title-group">
                        <h2>Centers</h2>
                        <span
                          className="admin-map-panel-count"
                          aria-label={`${allCentersList.length} ${allCentersList.length === 1 ? "center" : "centers"}`}
                        >
                          {allCentersList.length}
                        </span>
                      </div>
                      <button
                        type="button"
                        className="admin-map-panel-collapse-btn"
                        onClick={() => setPanelCollapsed(true)}
                        title="Collapse panel"
                        aria-label="Collapse panel"
                      >
                        <PanelLeftClose size={16} strokeWidth={2} aria-hidden="true" />
                      </button>
                    </div>
                    {renderPanelHeaderControls()}
                  </header>

                  <div className="admin-map-panel-body">
                    {renderPanelContent()}
                  </div>
                </>
              )}
            </MapOverlayPanel>
          )}

          {/* ---------------------------------------------------------
              TOP-LEFT FLOATING PILLS (Go Back + Collapsed Centers Button)
              --------------------------------------------------------- */}
          {!isMapping && !(isDrawingBuilding && redrawingBuildingId) && (
            <div className="admin-map-top-left-pills">
              {(deepLinkedHazardId || deepLinkedRescueId) && (
                <button
                  type="button"
                  className="admin-map-back-pill"
                  onClick={() => {
                    if (deepLinkedHazardId) {
                      handleEditReport({ id: deepLinkedHazardId });
                    } else if (deepLinkedRescueId) {
                      handleOpenRescueAlerts({ id: deepLinkedRescueId });
                    }
                  }}
                  aria-label={
                    deepLinkedHazardId
                      ? "Go back to Hazard Reports"
                      : "Go back to Rescue Alerts"
                  }
                >
                  <FontAwesomeIcon icon={faArrowLeft} className="admin-map-back-pill-icon" aria-hidden="true" />
                  <span className="admin-map-centers-pill-label">Go back</span>
                </button>
              )}

              {((!isMobile && panelCollapsed) || (isMobile && !mobileCentersSheetOpen)) && (
                <button
                  type="button"
                  className="admin-map-centers-pill admin-map-mobile-centers-pill"
                  onClick={() => {
                    if (isMobile) {
                      setMobileCentersSheetOpen(true);
                    } else {
                      setPanelCollapsed(false);
                    }
                  }}
                  aria-expanded="false"
                  aria-label={`Open centers panel, ${allCentersList.length} center${allCentersList.length === 1 ? "" : "s"}${
                    unmappedCentersCount > 0 ? `, ${unmappedCentersCount} center(s) not mapped` : ""
                  }${
                    unmappedBuildingsSummary.totalUnmappedBuildings > 0
                      ? `, ${unmappedBuildingsSummary.totalUnmappedBuildings} building(s) not mapped`
                      : ""
                  }`}
                >
                  <Building2 size={16} strokeWidth={2} className="admin-map-centers-pill-icon" aria-hidden="true" />
                  <span className="admin-map-centers-pill-label">
                    Centers ({allCentersList.length})
                  </span>
                  {(unmappedCentersCount > 0 || unmappedBuildingsSummary.totalUnmappedBuildings > 0) && (
                    <span
                      className="admin-map-sheet-badge"
                      title={
                        [
                          unmappedCentersCount > 0
                            ? `${unmappedCentersCount} unmapped center${unmappedCentersCount === 1 ? "" : "s"}`
                            : null,
                          unmappedBuildingsSummary.totalUnmappedBuildings > 0
                            ? `${unmappedBuildingsSummary.totalUnmappedBuildings} unmapped building${unmappedBuildingsSummary.totalUnmappedBuildings === 1 ? "" : "s"}`
                            : null,
                        ]
                          .filter(Boolean)
                          .join(" · ")
                      }
                      aria-hidden="true"
                    >
                      {unmappedCentersCount + unmappedBuildingsSummary.totalUnmappedBuildings}
                    </span>
                  )}
                </button>
              )}
            </div>
          )}

          {/* Mobile Bottom Sheet (Visible <= 768px when triggered) */}
          {isMobile && !isMapping && mobileCentersSheetOpen && !(isDrawingBuilding && redrawingBuildingId) && (
            <>
              <div
                className="admin-map-bottom-sheet-backdrop popover-backdrop"
                onClick={() => setMobileCentersSheetOpen(false)}
                aria-hidden="true"
              />
              <section
                ref={mobileSheetRef}
                className="admin-map-bottom-sheet is-open mobile-sheet-active"
                role="region"
                aria-label="Evacuation Centers"
              >
                <button
                  type="button"
                  className="admin-map-sheet-drag-handle"
                  onClick={() => setMobileCentersSheetOpen(false)}
                  onTouchStart={handleDragHandleTouchStart}
                  onTouchMove={handleDragHandleTouchMove}
                  onTouchEnd={handleDragHandleTouchEnd}
                  aria-label="Close centers panel"
                >
                  <span className="admin-map-sheet-handle-bar" aria-hidden="true" />
                </button>

                {selectedCenter && panelSubView === "map_rooms" ? (
                  <div className="admin-map-sheet-body is-map-rooms">
                    {renderMapRoomsView()}
                  </div>
                ) : (
                  <>
                    <header className="admin-map-panel-header is-mobile-sheet-header">
                      <div className="admin-map-panel-title-row">
                        <div className="admin-map-panel-title-group">
                          <h2>Centers</h2>
                          <span
                            className="admin-map-panel-count"
                            aria-label={`${allCentersList.length} ${allCentersList.length === 1 ? "center" : "centers"}`}
                          >
                            {allCentersList.length}
                          </span>
                        </div>

                        <button
                          type="button"
                          className="admin-map-sheet-close-btn admin-map-panel-collapse-btn"
                          onClick={() => setMobileCentersSheetOpen(false)}
                          aria-label="Close centers sheet"
                        >
                          <FontAwesomeIcon icon={faXmark} />
                        </button>
                      </div>
                      {renderPanelHeaderControls(false)}
                    </header>

                    <div className="admin-map-sheet-body">
                      {renderPanelContent()}
                    </div>
                  </>
                )}
              </section>
            </>
          )}

          {/* Phase 2: Center Details Modal over the map */}
          {renderCenterDetailsModal()}

          {/* Standalone Room Details Modal (Desktop Centered & Mobile Bottom Sheet) */}
          <RoomDetailsModal
            isOpen={roomModalOpen}
            room={selectedRoom}
            centers={centers}
            canManageRooms={canManageRooms}
            basePath={basePath}
            onClose={handleCloseRoomModal}
          />
          <BuildingDetailsModal
            isOpen={buildingModalOpen}
            buildingId={selectedBuildingId}
            isStaff={true}
            onClose={handleCloseBuildingModal}
          />
          {/* Bottom-right floating action buttons */}
          {!isMapping && !(isDrawingBuilding && redrawingBuildingId) && (
            <div
              className="admin-map-fab-bar"
              role="toolbar"
              aria-label="Admin quick actions"
            >
              <button
                type="button"
                className="admin-map-fab admin-map-fab--primary"
                onClick={handleOpenAddCenter}
                aria-label="Add Evacuation Center"
              >
                <Plus size={20} strokeWidth={2.25} aria-hidden="true" />
                <span className="admin-map-fab__tooltip" role="tooltip">
                  Add Evacuation Center
                </span>
              </button>

              <button
                type="button"
                className="admin-map-fab admin-map-fab--secondary"
                onClick={() => navigate(`${basePath}?tab=rescue`)}
                aria-label={`Rescue Alerts${openRescueCount > 0 ? ` (${openRescueCount} open)` : ""}`}
              >
                <LifeBuoy size={20} strokeWidth={2} aria-hidden="true" />
                {openRescueCount > 0 && (
                  <span className="admin-map-fab__badge" aria-hidden="true">
                    {openRescueCount}
                  </span>
                )}
                <span className="admin-map-fab__tooltip" role="tooltip">
                  Rescue alerts
                </span>
              </button>

              <button
                type="button"
                className={`admin-map-fab admin-map-fab--danger${pendingHazardReports.length > 0 ? " has-alerts" : ""}`}
                onClick={() => navigate(`${basePath}?tab=reports`)}
                aria-label={`Hazard Reports${pendingHazardReports.length > 0 ? ` (${pendingHazardReports.length} pending review)` : ""}`}
              >
                <AlertTriangle size={20} strokeWidth={2} aria-hidden="true" />
                {pendingHazardReports.length > 0 && (
                  <span className="admin-map-fab__badge is-warn" aria-hidden="true">
                    {pendingHazardReports.length}
                  </span>
                )}
                <span className="admin-map-fab__tooltip" role="tooltip">
                  Hazard reports
                </span>
              </button>
            </div>
          )}

          {/* Add Evacuation Center Modal (4-step wizard) */}
          {addCenterModalOpen && (
            <CenterFormModal
              mode="add"
              centerForm={addCenterForm}
              onChange={setAddCenterForm}
              barangays={barangaysData}
              saving={savingAddCenter}
              error={addCenterError}
              onClearError={() => setAddCenterError("")}
              onSubmit={handleSaveAddCenter}
              onClose={() => setAddCenterModalOpen(false)}
            />
          )}
        </main>
      </div>
    </div>
  );
}
