import test from "node:test";
import assert from "node:assert/strict";

import {
  applySelectedRouteOption,
  formatRouteOptionDelta,
  formatRouteOptionDistance,
  getActiveRouteOption,
  getRouteOptions,
} from "./routeOptions.js";

const SAMPLE_ROUTE = {
  evacuation_center: {
    id: 10,
    name: "SLSU",
    latitude: 10.391,
    longitude: 124.985,
    chosen_entrance: {
      index: 1,
      name: "Entrance 1",
      latitude: 10.391,
      longitude: 124.985,
      nearest_road: "Zamora Street",
    },
  },
  distance_km: 0.6,
  walking_distance_meters: 600,
  estimated_time_min: 8,
  route: [
    [10.388, 124.985],
    [10.391, 124.985],
  ],
  route_options: [
    {
      id: "primary",
      label: "Recommended",
      is_primary: true,
      via_road: "Zamora Street",
      chosen_entrance: {
        index: 1,
        name: "Entrance 1",
        latitude: 10.391,
        longitude: 124.985,
      },
      distance_km: 0.6,
      walking_distance_meters: 600,
      walking_duration_seconds: 435,
      estimated_time_min: 8,
      delta_distance_meters: 0,
      delta_time_min: 0,
      passes_hazard_zone: false,
      route: [
        [10.388, 124.985],
        [10.391, 124.985],
      ],
      start_leg: [
        [10.388, 124.985],
        [10.388, 124.985],
      ],
      final_leg: [
        [10.391, 124.985],
        [10.391, 124.985],
      ],
    },
    {
      id: "alt-1",
      label: "Alternative 1",
      is_primary: false,
      via_road: "Rizal Street",
      chosen_entrance: {
        index: 2,
        name: "Entrance 2",
        latitude: 10.392,
        longitude: 124.986,
      },
      distance_km: 0.78,
      walking_distance_meters: 780,
      walking_duration_seconds: 566,
      estimated_time_min: 10,
      delta_distance_meters: 180,
      delta_time_min: 2,
      passes_hazard_zone: false,
      route: [
        [10.388, 124.985],
        [10.389, 124.987],
        [10.392, 124.986],
      ],
      start_leg: [
        [10.388, 124.985],
        [10.388, 124.985],
      ],
      final_leg: [
        [10.392, 124.986],
        [10.392, 124.986],
      ],
    },
  ],
};

test("getRouteOptions returns available options and wraps legacy single-route payloads", () => {
  assert.equal(getRouteOptions(SAMPLE_ROUTE).length, 2);
  assert.equal(getRouteOptions({ no_roads_available: true, route: [] }).length, 0);

  const legacy = {
    distance_km: 0.5,
    walking_distance_meters: 500,
    estimated_time_min: 6,
    route: [
      [10.38, 124.98],
      [10.39, 124.98],
    ],
  };
  const wrapped = getRouteOptions(legacy);
  assert.equal(wrapped.length, 1);
  assert.equal(wrapped[0].id, "primary");
  assert.equal(wrapped[0].label, "Recommended");
});

test("applySelectedRouteOption swaps geometry, entrance, distance, and ETA while keeping center metadata", () => {
  const active = applySelectedRouteOption(SAMPLE_ROUTE, "alt-1");
  assert.equal(active.selected_route_id, "alt-1");
  assert.equal(active.via_road, "Rizal Street");
  assert.equal(active.walking_distance_meters, 780);
  assert.equal(active.estimated_time_min, 10);
  assert.equal(active.chosen_entrance.name, "Entrance 2");
  assert.equal(active.evacuation_center.chosen_entrance.name, "Entrance 2");
  assert.equal(active.evacuation_center.id, 10);
  assert.equal(active.route.length, 3);
  assert.equal(active.route_options.length, 2);

  // Unknown id falls back to primary
  assert.equal(getActiveRouteOption(SAMPLE_ROUTE, "missing").id, "primary");
});

test("distance and delta formatters produce concise resident-friendly labels", () => {
  assert.equal(formatRouteOptionDistance({ walking_distance_meters: 620, distance_km: 0.62 }), "620 m");
  assert.equal(formatRouteOptionDistance({ walking_distance_meters: 1250, distance_km: 1.25 }), "1.3 km");
  assert.equal(formatRouteOptionDelta({ is_primary: true, delta_time_min: 0 }), "");
  assert.equal(formatRouteOptionDelta({ is_primary: false, delta_time_min: 2, delta_distance_meters: 160 }), "+2 min");
  assert.equal(formatRouteOptionDelta({ is_primary: false, delta_time_min: 0, delta_distance_meters: 45 }), "+45 m");
  assert.equal(formatRouteOptionDelta({ is_primary: false, delta_time_min: 0, delta_distance_meters: 10 }), "Similar time");
});
