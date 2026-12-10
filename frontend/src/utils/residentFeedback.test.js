import test from "node:test";
import assert from "node:assert/strict";

import {
  FEEDBACK_CATEGORIES,
  FEEDBACK_NEED_OPTIONS,
  formatFeedbackLocation,
  formatRoomLabel,
  getFeedbackCategoryLabel,
  getFeedbackNeedLabel,
  getFeedbackStatusMeta,
  sortResidentFeedback,
  validateResidentFeedbackDraft,
} from "./residentFeedback.js";

test("feedback category and need labels resolve cleanly", () => {
  assert.ok(FEEDBACK_CATEGORIES.length >= 4);
  assert.ok(FEEDBACK_NEED_OPTIONS.length >= 8);
  assert.equal(getFeedbackCategoryLabel("need_request"), "Need / Supply Request");
  assert.equal(getFeedbackCategoryLabel("facility_condition"), "Facility Condition");
  assert.equal(getFeedbackNeedLabel("water"), "Water");
  assert.equal(getFeedbackNeedLabel("hygiene_kit"), "Hygiene Kit");
  assert.equal(getFeedbackNeedLabel("unknown_key"), "unknown_key");
});

test("status metadata maps new, reviewed, and addressed", () => {
  assert.equal(getFeedbackStatusMeta("new").label, "New");
  assert.equal(getFeedbackStatusMeta("new").variant, "pending");
  assert.equal(getFeedbackStatusMeta("reviewed").label, "Reviewed");
  assert.equal(getFeedbackStatusMeta("reviewed").variant, "responding");
  assert.equal(getFeedbackStatusMeta("addressed").label, "Addressed");
  assert.equal(getFeedbackStatusMeta("addressed").variant, "resolved");
  assert.equal(getFeedbackStatusMeta("other").label, "New");
});

test("formatFeedbackLocation joins center, building, and room cleanly", () => {
  assert.equal(formatRoomLabel("104"), "Room 104");
  assert.equal(formatRoomLabel("Room100"), "Room100");
  assert.equal(formatRoomLabel("Room 2B"), "Room 2B");
  assert.equal(
    formatFeedbackLocation({
      center_name: "Sogod National High School",
      building_name: "Building A",
      room_number: "104",
    }),
    "Sogod National High School · Building A · Room 104",
  );
  assert.equal(
    formatFeedbackLocation({
      center_name: "SLSU",
      building_name: "Central Building",
      room_number: "Room100",
    }),
    "SLSU · Central Building · Room100",
  );
  assert.equal(
    formatFeedbackLocation({
      center_name: "Sogod Gymnasium",
      building_name: null,
      room_number: null,
    }),
    "Sogod Gymnasium",
  );
  assert.equal(formatFeedbackLocation({}), "General");
});

test("validateResidentFeedbackDraft enforces message length, category, and rating", () => {
  assert.match(
    validateResidentFeedbackDraft({ category: "invalid", message: "Long enough message." }) || "",
    /category/i,
  );
  assert.match(
    validateResidentFeedbackDraft({ category: "experience", message: "Hi" }) || "",
    /at least 5/i,
  );
  assert.match(
    validateResidentFeedbackDraft({
      category: "experience",
      rating: 6,
      message: "Valid length message here.",
    }) || "",
    /1 and 5/i,
  );
  assert.equal(
    validateResidentFeedbackDraft({
      category: "need_request",
      rating: 5,
      message: "We need drinking water and blankets for our family.",
    }),
    null,
  );
});

test("sortResidentFeedback orders new, then reviewed, then addressed (newest first within each)", () => {
  const ordered = sortResidentFeedback([
    { id: 1, status: "addressed", created_at: "2026-12-11T05:00:00Z" },
    { id: 2, status: "reviewed", created_at: "2026-12-11T04:00:00Z" },
    { id: 3, status: "new", created_at: "2026-12-11T01:00:00Z" },
    { id: 4, status: "new", created_at: "2026-12-11T03:00:00Z" },
    { id: 5, status: "reviewed", created_at: "2026-12-11T06:00:00Z" },
  ]);
  assert.deepEqual(
    ordered.map((item) => [item.id, item.status]),
    [
      [4, "new"],
      [3, "new"],
      [5, "reviewed"],
      [2, "reviewed"],
      [1, "addressed"],
    ],
  );
});
