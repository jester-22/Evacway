export const FEEDBACK_CATEGORIES = Object.freeze([
  {
    value: "need_request",
    label: "Need / Supply Request",
    shortLabel: "Need Request",
    description: "Request food, water, medicine, blankets, or other assistance",
  },
  {
    value: "facility_condition",
    label: "Facility Condition",
    shortLabel: "Facility",
    description: "Report shelter, room, power, water, or sanitation issues",
  },
  {
    value: "safety_accessibility",
    label: "Safety / Accessibility",
    shortLabel: "Safety",
    description: "Share safety, crowd, senior, PWD, or access concerns",
  },
  {
    value: "experience",
    label: "General Experience",
    shortLabel: "Experience",
    description: "Share feedback about your evacuation stay or app experience",
  },
]);

export const FEEDBACK_NEED_OPTIONS = Object.freeze([
  { value: "food", label: "Food" },
  { value: "water", label: "Water" },
  { value: "medicine", label: "Medicine" },
  { value: "blankets", label: "Blankets / Mats" },
  { value: "hygiene_kit", label: "Hygiene Kit" },
  { value: "power_lighting", label: "Power / Lighting" },
  { value: "sanitation", label: "Sanitation / CR" },
  { value: "medical_attention", label: "Medical Attention" },
]);

export const FEEDBACK_STATUS_META = Object.freeze({
  new: { label: "New", variant: "pending", rank: 0 },
  reviewed: { label: "Reviewed", variant: "responding", rank: 1 },
  addressed: { label: "Addressed", variant: "resolved", rank: 2 },
});

export function getFeedbackStatusRank(status) {
  return FEEDBACK_STATUS_META[status]?.rank ?? 3;
}

export function sortResidentFeedback(items = []) {
  if (!Array.isArray(items)) return [];
  return [...items].sort((a, b) => {
    const rankDiff = getFeedbackStatusRank(a?.status) - getFeedbackStatusRank(b?.status);
    if (rankDiff !== 0) return rankDiff;
    const timeA = a?.created_at ? Date.parse(a.created_at) : 0;
    const timeB = b?.created_at ? Date.parse(b.created_at) : 0;
    if (Number.isFinite(timeA) && Number.isFinite(timeB) && timeA !== timeB) {
      return timeB - timeA;
    }
    return Number(b?.id || 0) - Number(a?.id || 0);
  });
}

const CATEGORY_MAP = new Map(FEEDBACK_CATEGORIES.map((item) => [item.value, item]));
const NEED_MAP = new Map(FEEDBACK_NEED_OPTIONS.map((item) => [item.value, item.label]));

export function getFeedbackCategoryLabel(value) {
  return CATEGORY_MAP.get(value)?.label || value || "Feedback";
}

export function getFeedbackNeedLabel(value) {
  return NEED_MAP.get(value) || value || "";
}

export function getFeedbackStatusMeta(status) {
  return FEEDBACK_STATUS_META[status] || FEEDBACK_STATUS_META.new;
}

export function formatRoomLabel(roomNumber) {
  const trimmed = String(roomNumber || "").trim();
  if (!trimmed) return "";
  return /^room\b/i.test(trimmed) || /^room\d/i.test(trimmed) ? trimmed : `Room ${trimmed}`;
}

export function formatFeedbackLocation(item) {
  if (!item) return "General";
  const parts = [
    item.center_name,
    item.building_name,
    item.room_number ? formatRoomLabel(item.room_number) : null,
  ].filter(Boolean);
  return parts.length > 0 ? parts.join(" · ") : "General";
}

export function validateResidentFeedbackDraft({ category, message, rating }) {
  if (!CATEGORY_MAP.has(category)) {
    return "Please choose a valid feedback category.";
  }
  const trimmed = String(message || "").trim();
  if (trimmed.length < 5) {
    return "Please describe your situation or feedback (at least 5 characters).";
  }
  if (trimmed.length > 1500) {
    return "Message must be 1,500 characters or fewer.";
  }
  if (rating !== null && rating !== undefined && rating !== "") {
    const parsed = Number(rating);
    if (!Number.isInteger(parsed) || parsed < 1 || parsed > 5) {
      return "Rating must be between 1 and 5 stars.";
    }
  }
  return null;
}
