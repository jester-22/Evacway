export function getRouteOptions(route) {
  if (!route || route.no_roads_available) return [];
  if (Array.isArray(route.route_options) && route.route_options.length > 0) {
    return route.route_options.filter(
      (opt) => opt && Array.isArray(opt.route) && opt.route.length > 0,
    );
  }
  if (Array.isArray(route.route) && route.route.length > 0) {
    return [
      {
        id: "primary",
        label: "Recommended",
        is_primary: true,
        via_road: route.via_road || route.evacuation_center?.chosen_entrance?.nearest_road || null,
        chosen_entrance: route.chosen_entrance || route.evacuation_center?.chosen_entrance || null,
        distance_km: route.distance_km,
        walking_distance_meters: route.walking_distance_meters,
        walking_duration_seconds: route.walking_duration_seconds,
        estimated_time_min: route.estimated_time_min,
        delta_distance_meters: 0,
        delta_time_min: 0,
        passes_hazard_zone: Boolean(route.passes_hazard_zone),
        hazard_distance_meters: Number(route.hazard_distance_meters || 0),
        route: route.route,
        start_leg: route.start_leg,
        final_leg: route.final_leg,
        start_snapped_location: route.start_snapped_location,
        target_snapped_location: route.target_snapped_location,
      },
    ];
  }
  return [];
}

export function getActiveRouteOption(route, selectedId) {
  const options = getRouteOptions(route);
  if (options.length === 0) return null;
  if (selectedId) {
    const match = options.find((opt) => String(opt.id) === String(selectedId));
    if (match) return match;
  }
  return options[0];
}

export function applySelectedRouteOption(baseRoute, selectedId) {
  if (!baseRoute || baseRoute.no_roads_available) return baseRoute;
  const option = getActiveRouteOption(baseRoute, selectedId);
  if (!option) return baseRoute;

  const chosenEntrance =
    option.chosen_entrance ||
    baseRoute.chosen_entrance ||
    baseRoute.evacuation_center?.chosen_entrance ||
    null;

  const updatedCenter = baseRoute.evacuation_center
    ? {
        ...baseRoute.evacuation_center,
        ...(chosenEntrance
          ? {
              chosen_entrance: chosenEntrance,
              latitude: chosenEntrance.latitude ?? baseRoute.evacuation_center.latitude,
              longitude: chosenEntrance.longitude ?? baseRoute.evacuation_center.longitude,
            }
          : {}),
      }
    : baseRoute.evacuation_center;

  return {
    ...baseRoute,
    evacuation_center: updatedCenter,
    chosen_entrance: chosenEntrance,
    selected_route_id: option.id,
    selected_route_label: option.label || "Recommended",
    via_road: option.via_road ?? baseRoute.via_road ?? null,
    distance_km: option.distance_km ?? baseRoute.distance_km,
    walking_distance_meters:
      option.walking_distance_meters ?? baseRoute.walking_distance_meters,
    walking_duration_seconds:
      option.walking_duration_seconds ?? baseRoute.walking_duration_seconds,
    estimated_time_min: option.estimated_time_min ?? baseRoute.estimated_time_min,
    passes_hazard_zone: Boolean(option.passes_hazard_zone),
    hazard_distance_meters: Number(option.hazard_distance_meters || 0),
    route: option.route,
    start_leg: option.start_leg ?? baseRoute.start_leg,
    final_leg: option.final_leg ?? baseRoute.final_leg,
    start_snapped_location:
      option.start_snapped_location ?? baseRoute.start_snapped_location,
    target_snapped_location:
      option.target_snapped_location ?? baseRoute.target_snapped_location,
  };
}

export function formatRouteOptionDistance(option) {
  const meters = Number(option?.walking_distance_meters);
  if (Number.isFinite(meters) && meters > 0 && meters < 1000) {
    return `${Math.round(meters)} m`;
  }
  const km = Number(option?.distance_km);
  if (Number.isFinite(km) && km > 0) {
    return `${km.toFixed(1)} km`;
  }
  return "—";
}

export function formatRouteOptionVia(option) {
  const rawVia = String(option?.via_road || "").trim();
  if (rawVia && !/^unnamed\b/i.test(rawVia) && rawVia.toLowerCase() !== "road") {
    return `via ${rawVia}`;
  }
  const entName = String(option?.chosen_entrance?.name || "").trim();
  if (entName) {
    return `via ${entName}`;
  }
  return "Walking path";
}

export function formatRouteOptionShortLabel(option, index = 0) {
  if (option?.is_primary || index === 0) return "Best";
  const match = String(option?.label || "").match(/(\d+)/);
  return match ? `Alt ${match[1]}` : `Alt ${index}`;
}

export function formatRouteOptionDelta(option) {
  if (!option || option.is_primary) return "";
  const deltaMin = Number(option.delta_time_min);
  if (Number.isFinite(deltaMin) && deltaMin > 0) {
    return `+${deltaMin} min`;
  }
  if (Number.isFinite(deltaMin) && deltaMin < 0) {
    return `${deltaMin} min`;
  }
  const deltaMeters = Number(option.delta_distance_meters);
  if (Number.isFinite(deltaMeters) && deltaMeters >= 20) {
    return `+${Math.round(deltaMeters)} m`;
  }
  return "Similar time";
}
