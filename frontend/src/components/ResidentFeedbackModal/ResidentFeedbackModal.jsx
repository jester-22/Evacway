import { useMemo, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import {
  faArrowLeft,
  faCheckCircle,
  faChevronRight,
  faCommentDots,
  faPaperPlane,
  faStar,
  faTriangleExclamation,
  faXmark,
  faBuilding,
  faClock,
  faReply,
} from "@fortawesome/free-solid-svg-icons";
import PublicMapDialogShell from "../PublicMapDialogShell/PublicMapDialogShell";
import { api } from "../../services/api";
import { queryKeys, useMyResidentFeedback } from "../../hooks/useEvacuationQueries";
import { formatManilaDateTime } from "../../utils/dateTime";
import {
  FEEDBACK_CATEGORIES,
  FEEDBACK_NEED_OPTIONS,
  formatFeedbackLocation,
  formatRoomLabel,
  getFeedbackCategoryLabel,
  getFeedbackNeedLabel,
  getFeedbackStatusMeta,
  validateResidentFeedbackDraft,
} from "../../utils/residentFeedback";
import "./ResidentFeedbackModal.css";

export default function ResidentFeedbackModal(props) {
  if (!props.isOpen) return null;
  const resetKey = `${props.initialTab || "submit"}:${props.focusedFeedbackId ?? ""}`;
  return <ResidentFeedbackModalContent key={resetKey} {...props} />;
}

function ResidentFeedbackModalContent({
  onClose,
  initialTab = "submit",
  focusedFeedbackId = null,
  myCenter = null,
  evacCenters = null,
  buildingsGeoJSON = null,
  isOnline = true,
}) {
  const queryClient = useQueryClient();
  const assignedCenterId = myCenter?.evacuation_center?.id ?? null;
  const assignedCenterName = myCenter?.evacuation_center?.name || null;
  const assignedBuildingId = myCenter?.room?.building_id ?? null;
  const assignedBuildingName = myCenter?.room?.building_name || null;
  const assignedRoomNumber = myCenter?.room?.room_number || null;

  const [activeTab, setActiveTab] = useState(initialTab || "submit");
  const [category, setCategory] = useState("need_request");
  const [selectedNeeds, setSelectedNeeds] = useState([]);
  const [rating, setRating] = useState(null);
  const [message, setMessage] = useState("");
  const [selectedCenterId, setSelectedCenterId] = useState(
    assignedCenterId != null ? String(assignedCenterId) : "",
  );
  const [selectedBuildingId, setSelectedBuildingId] = useState(
    assignedBuildingId != null ? String(assignedBuildingId) : "",
  );
  const [submitting, setSubmitting] = useState(false);
  const [error, setError] = useState("");
  const [submittedSuccess, setSubmittedSuccess] = useState(false);
  const [selectedSubmissionId, setSelectedSubmissionId] = useState(
    focusedFeedbackId != null ? String(focusedFeedbackId) : null,
  );

  const myFeedbackQuery = useMyResidentFeedback({
    enabled: true,
  });
  const submissions = useMemo(
    () => myFeedbackQuery.data?.feedback || [],
    [myFeedbackQuery.data],
  );

  const centerOptions = useMemo(() => {
    const features = Array.isArray(evacCenters?.features) ? evacCenters.features : [];
    const seen = new Set();
    const list = [];
    features.forEach((feature) => {
      const props = feature?.properties || feature;
      const id = props?.id ?? feature?.id;
      const name = props?.name;
      if (id == null || !name || seen.has(String(id))) return;
      seen.add(String(id));
      list.push({ id: String(id), name });
    });
    if (assignedCenterId != null && assignedCenterName && !seen.has(String(assignedCenterId))) {
      list.unshift({ id: String(assignedCenterId), name: assignedCenterName });
    }
    return list.sort((a, b) => a.name.localeCompare(b.name));
  }, [evacCenters, assignedCenterId, assignedCenterName]);

  const buildingOptions = useMemo(() => {
    if (!selectedCenterId) return [];
    const features = Array.isArray(buildingsGeoJSON?.features) ? buildingsGeoJSON.features : [];
    const seen = new Set();
    const list = [];
    features.forEach((feature) => {
      const props = feature?.properties || feature;
      const bCenterId = props?.evacuation_center_id ?? props?.center_id;
      if (String(bCenterId) !== String(selectedCenterId)) return;
      const id = props?.id ?? feature?.id;
      const name = props?.name;
      if (id == null || !name || seen.has(String(id))) return;
      seen.add(String(id));
      list.push({ id: String(id), name });
    });
    if (
      String(selectedCenterId) === String(assignedCenterId) &&
      assignedBuildingId != null &&
      assignedBuildingName &&
      !seen.has(String(assignedBuildingId))
    ) {
      list.unshift({ id: String(assignedBuildingId), name: assignedBuildingName });
    }
    return list.sort((a, b) => a.name.localeCompare(b.name));
  }, [buildingsGeoJSON, selectedCenterId, assignedCenterId, assignedBuildingId, assignedBuildingName]);

  const selectedSubmission = useMemo(() => {
    if (selectedSubmissionId == null) return null;
    return submissions.find((item) => String(item.id) === String(selectedSubmissionId)) || null;
  }, [submissions, selectedSubmissionId]);

  const isUsingAssignedLocation =
    assignedCenterId != null &&
    String(selectedCenterId) === String(assignedCenterId) &&
    (assignedBuildingId == null || String(selectedBuildingId) === String(assignedBuildingId));

  function toggleNeed(value) {
    setSelectedNeeds((prev) =>
      prev.includes(value) ? prev.filter((item) => item !== value) : [...prev, value]
    );
  }

  function handleCenterChange(nextCenterId) {
    setSelectedCenterId(nextCenterId);
    if (nextCenterId && String(nextCenterId) === String(assignedCenterId)) {
      setSelectedBuildingId(assignedBuildingId != null ? String(assignedBuildingId) : "");
    } else {
      setSelectedBuildingId("");
    }
  }

  async function handleSubmit(event) {
    event.preventDefault();
    setError("");

    if (!isOnline) {
      setError("You are currently offline. Connect to the internet to send feedback.");
      return;
    }

    const validationError = validateResidentFeedbackDraft({
      category,
      message,
      rating,
    });
    if (validationError) {
      setError(validationError);
      return;
    }

    setSubmitting(true);
    try {
      const payload = {
        category,
        needs: selectedNeeds,
        rating: rating ?? null,
        message: message.trim(),
        evacuation_center_id: selectedCenterId ? Number(selectedCenterId) : null,
        building_id: selectedCenterId && selectedBuildingId ? Number(selectedBuildingId) : null,
      };
      await api.submitResidentFeedback(payload);
      await queryClient.invalidateQueries({ queryKey: queryKeys.myResidentFeedback });
      setMessage("");
      setSelectedNeeds([]);
      setRating(null);
      setSubmittedSuccess(true);
    } catch (err) {
      setError(err?.message || "Could not submit your feedback. Please try again.");
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <PublicMapDialogShell onClose={onClose} labelledBy="resident-feedback-title">
      <div
        className="rfb-modal"
        onClick={(event) => event.stopPropagation()}
      >
        <header className="rfb-header">
          <div className="rfb-header-title">
            <span className="rfb-header-icon" aria-hidden="true">
              <FontAwesomeIcon icon={faCommentDots} />
            </span>
            <div>
              <h3 id="resident-feedback-title">Feedback &amp; Needs</h3>
              <p>Share your situation, shelter needs, or experience with LGU staff.</p>
            </div>
          </div>
          <button
            type="button"
            className="rfb-close-btn"
            onClick={onClose}
            aria-label="Close feedback dialog"
            title="Close"
          >
            <FontAwesomeIcon icon={faXmark} />
          </button>
        </header>

        <div className="rfb-tabs" role="tablist" aria-label="Feedback views">
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "submit"}
            className={`rfb-tab ${activeTab === "submit" ? "is-active" : ""}`}
            onClick={() => {
              setActiveTab("submit");
              setSubmittedSuccess(false);
              setSelectedSubmissionId(null);
            }}
          >
            Send Feedback
          </button>
          <button
            type="button"
            role="tab"
            aria-selected={activeTab === "history"}
            className={`rfb-tab ${activeTab === "history" ? "is-active" : ""}`}
            onClick={() => {
              setActiveTab("history");
              setSelectedSubmissionId(null);
            }}
          >
            <span>My Submissions</span>
            {submissions.length > 0 && (
              <span className="rfb-tab-count">{submissions.length}</span>
            )}
          </button>
        </div>

        <div className="rfb-body">
          {activeTab === "submit" ? (
            submittedSuccess ? (
              <div className="rfb-success-state" role="status">
                <div className="rfb-success-icon" aria-hidden="true">
                  <FontAwesomeIcon icon={faCheckCircle} />
                </div>
                <h4>Feedback sent to LGU &amp; Admin staff</h4>
                <p>
                  Thank you for letting us know. Staff have been notified and you can track
                  their status or reply under <strong>My Submissions</strong>.
                </p>
                <div className="rfb-success-actions">
                  <button
                    type="button"
                    className="rfb-btn rfb-btn-primary"
                    onClick={() => {
                      setSubmittedSuccess(false);
                      setActiveTab("history");
                    }}
                  >
                    View My Submissions
                  </button>
                  <button
                    type="button"
                    className="rfb-btn rfb-btn-secondary"
                    onClick={() => setSubmittedSuccess(false)}
                  >
                    Send Another
                  </button>
                </div>
              </div>
            ) : (
              <form className="rfb-form" onSubmit={handleSubmit} noValidate>
                {!isOnline && (
                  <div className="rfb-offline-notice" role="status">
                    <FontAwesomeIcon icon={faTriangleExclamation} aria-hidden="true" />
                    <span>You are offline. Reconnect to send feedback to staff.</span>
                  </div>
                )}

                <div className="rfb-field">
                  <label className="rfb-label">What is this about?</label>
                  <div className="rfb-category-grid" role="radiogroup" aria-label="Feedback category">
                    {FEEDBACK_CATEGORIES.map((item) => {
                      const active = category === item.value;
                      return (
                        <button
                          key={item.value}
                          type="button"
                          role="radio"
                          aria-checked={active}
                          className={`rfb-category-card ${active ? "is-active" : ""}`}
                          onClick={() => setCategory(item.value)}
                        >
                          <strong>{item.label}</strong>
                          <span>{item.description}</span>
                        </button>
                      );
                    })}
                  </div>
                </div>

                <div className="rfb-field">
                  <label className="rfb-label">
                    Specific needs <span className="rfb-optional">(optional)</span>
                  </label>
                  <div className="rfb-needs-wrap">
                    {FEEDBACK_NEED_OPTIONS.map((need) => {
                      const active = selectedNeeds.includes(need.value);
                      return (
                        <button
                          key={need.value}
                          type="button"
                          aria-pressed={active}
                          className={`rfb-need-chip ${active ? "is-active" : ""}`}
                          onClick={() => toggleNeed(need.value)}
                        >
                          {need.label}
                        </button>
                      );
                    })}
                  </div>
                </div>

                <div className="rfb-location-grid">
                  <div className="rfb-field">
                    <label className="rfb-label" htmlFor="rfb-center-select">
                      Evacuation center <span className="rfb-optional">(optional)</span>
                    </label>
                    <select
                      id="rfb-center-select"
                      className="rfb-select"
                      value={selectedCenterId}
                      onChange={(e) => handleCenterChange(e.target.value)}
                    >
                      <option value="">General (not tied to a center)</option>
                      {centerOptions.map((c) => (
                        <option key={c.id} value={c.id}>
                          {c.name}
                          {assignedCenterId != null && String(c.id) === String(assignedCenterId)
                            ? " (Assigned)"
                            : ""}
                        </option>
                      ))}
                    </select>
                  </div>

                  {selectedCenterId && buildingOptions.length > 0 && (
                    <div className="rfb-field">
                      <label className="rfb-label" htmlFor="rfb-building-select">
                        Building <span className="rfb-optional">(optional)</span>
                      </label>
                      <select
                        id="rfb-building-select"
                        className="rfb-select"
                        value={selectedBuildingId}
                        onChange={(e) => setSelectedBuildingId(e.target.value)}
                      >
                        <option value="">Whole evacuation center</option>
                        {buildingOptions.map((b) => (
                          <option key={b.id} value={b.id}>
                            {b.name}
                            {assignedBuildingId != null && String(b.id) === String(assignedBuildingId)
                              ? " (Assigned)"
                              : ""}
                          </option>
                        ))}
                      </select>
                    </div>
                  )}
                </div>

                {isUsingAssignedLocation && assignedRoomNumber && (
                  <div className="rfb-assigned-hint">
                    <FontAwesomeIcon icon={faBuilding} aria-hidden="true" />
                    <span>
                      Your assigned room (<strong>{formatRoomLabel(assignedRoomNumber)}</strong>) will be
                      shared with staff so they can locate you quickly.
                    </span>
                  </div>
                )}

                <div className="rfb-field">
                  <label className="rfb-label">
                    Experience rating <span className="rfb-optional">(optional)</span>
                  </label>
                  <div className="rfb-rating-row" role="group" aria-label="Experience rating from 1 to 5 stars">
                    {[1, 2, 3, 4, 5].map((star) => (
                      <button
                        key={star}
                        type="button"
                        className={`rfb-star-btn ${rating != null && star <= rating ? "is-filled" : ""}`}
                        onClick={() => setRating(rating === star ? null : star)}
                        aria-label={`${star} ${star === 1 ? "star" : "stars"}`}
                        aria-pressed={rating != null && star <= rating}
                      >
                        <FontAwesomeIcon icon={faStar} />
                      </button>
                    ))}
                    {rating != null && (
                      <span className="rfb-rating-text">{rating} / 5</span>
                    )}
                  </div>
                </div>

                <div className="rfb-field">
                  <div className="rfb-label-row">
                    <label className="rfb-label" htmlFor="rfb-message">
                      Details <span className="rfb-required">*</span>
                    </label>
                    <span className="rfb-char-count">{message.trim().length} / 1500</span>
                  </div>
                  <textarea
                    id="rfb-message"
                    className="rfb-textarea"
                    rows={4}
                    maxLength={1500}
                    placeholder="Describe your situation, urgent needs, shelter conditions, or suggestions..."
                    value={message}
                    onChange={(e) => setMessage(e.target.value)}
                    required
                  />
                </div>

                {error && (
                  <div className="rfb-error" role="alert">
                    {error}
                  </div>
                )}

                <div className="rfb-footer">
                  <button
                    type="button"
                    className="rfb-btn rfb-btn-secondary"
                    onClick={onClose}
                    disabled={submitting}
                  >
                    Cancel
                  </button>
                  <button
                    type="submit"
                    className="rfb-btn rfb-btn-primary"
                    disabled={submitting || !isOnline}
                  >
                    <FontAwesomeIcon icon={faPaperPlane} aria-hidden="true" />
                    <span>{submitting ? "Sending..." : "Send Feedback"}</span>
                  </button>
                </div>
              </form>
            )
          ) : selectedSubmission ? (
            <div className="rfb-detail-view">
              <div className="rfb-detail-topbar">
                <button
                  type="button"
                  className="rfb-back-btn"
                  onClick={() => setSelectedSubmissionId(null)}
                >
                  <FontAwesomeIcon icon={faArrowLeft} aria-hidden="true" />
                  <span>Back to My Submissions</span>
                </button>
                <span className="rfb-detail-ref">#{selectedSubmission.id}</span>
              </div>

              <div className="rfb-detail-head">
                <div className="rfb-detail-badges">
                  <span className="rfb-category-badge">
                    {getFeedbackCategoryLabel(selectedSubmission.category)}
                  </span>
                  <span className={`rfb-status-pill is-${selectedSubmission.status || "new"}`}>
                    {getFeedbackStatusMeta(selectedSubmission.status).label}
                  </span>
                </div>
                <span className="rfb-history-time">
                  <FontAwesomeIcon icon={faClock} aria-hidden="true" />{" "}
                  {selectedSubmission.created_at
                    ? formatManilaDateTime(selectedSubmission.created_at)
                    : ""}
                </span>
              </div>

              <div className="rfb-progress-steps" aria-label="Submission status progress">
                {[
                  { key: "new", label: "Submitted" },
                  { key: "reviewed", label: "Reviewed" },
                  { key: "addressed", label: "Addressed" },
                ].map((step, idx) => {
                  const statusOrder = { new: 0, reviewed: 1, addressed: 2 };
                  const currentRank = statusOrder[selectedSubmission.status] ?? 0;
                  const isDone = idx <= currentRank;
                  const isCurrent = idx === currentRank;
                  return (
                    <div
                      key={step.key}
                      className={`rfb-progress-step ${isDone ? "is-done" : ""} ${isCurrent ? "is-current" : ""}`}
                    >
                      <span className="rfb-progress-dot" aria-hidden="true" />
                      <span>{step.label}</span>
                    </div>
                  );
                })}
              </div>

              <div className="rfb-detail-location-grid">
                <div className="rfb-detail-loc-item">
                  <span className="rfb-detail-loc-label">Evacuation Center</span>
                  <strong>{selectedSubmission.center_name || "General"}</strong>
                </div>
                {selectedSubmission.building_name && (
                  <div className="rfb-detail-loc-item">
                    <span className="rfb-detail-loc-label">Building</span>
                    <strong>{selectedSubmission.building_name}</strong>
                  </div>
                )}
                {selectedSubmission.room_number && (
                  <div className="rfb-detail-loc-item">
                    <span className="rfb-detail-loc-label">Room</span>
                    <strong>{formatRoomLabel(selectedSubmission.room_number)}</strong>
                  </div>
                )}
              </div>

              {Array.isArray(selectedSubmission.needs) && selectedSubmission.needs.length > 0 && (
                <div className="rfb-detail-section">
                  <span className="rfb-detail-section-label">Requested needs</span>
                  <div className="rfb-history-needs">
                    {selectedSubmission.needs.map((need) => (
                      <span key={need} className="rfb-history-need-tag is-detail">
                        {getFeedbackNeedLabel(need)}
                      </span>
                    ))}
                  </div>
                </div>
              )}

              {selectedSubmission.rating != null && (
                <div className="rfb-detail-section">
                  <span className="rfb-detail-section-label">Experience rating</span>
                  <div
                    className="rfb-history-rating is-detail"
                    aria-label={`Rated ${selectedSubmission.rating} out of 5`}
                  >
                    {[1, 2, 3, 4, 5].map((star) => (
                      <FontAwesomeIcon
                        key={star}
                        icon={faStar}
                        className={star <= selectedSubmission.rating ? "is-filled" : ""}
                      />
                    ))}
                    <span className="rfb-rating-text">{selectedSubmission.rating} / 5</span>
                  </div>
                </div>
              )}

              <div className="rfb-detail-section">
                <span className="rfb-detail-section-label">Your message</span>
                <div className="rfb-detail-message">{selectedSubmission.message}</div>
              </div>

              <div className="rfb-detail-section">
                <span className="rfb-detail-section-label">LGU / Admin Response</span>
                {selectedSubmission.staff_response ? (
                  <div className="rfb-staff-reply is-detail">
                    <div className="rfb-staff-reply-head">
                      <strong>
                        <FontAwesomeIcon icon={faReply} aria-hidden="true" />{" "}
                        {selectedSubmission.handled_by_name || "LGU / Admin Staff"}
                      </strong>
                      {selectedSubmission.handled_at && (
                        <span>{formatManilaDateTime(selectedSubmission.handled_at)}</span>
                      )}
                    </div>
                    <p>{selectedSubmission.staff_response}</p>
                  </div>
                ) : selectedSubmission.status !== "new" ? (
                  <div className="rfb-status-update-note">
                    <strong>
                      Marked as {getFeedbackStatusMeta(selectedSubmission.status).label}
                    </strong>
                    <p>
                      {selectedSubmission.handled_by_name
                        ? `Updated by ${selectedSubmission.handled_by_name}`
                        : "Updated by LGU / Admin staff"}
                      {selectedSubmission.handled_at
                        ? ` on ${formatManilaDateTime(selectedSubmission.handled_at)}`
                        : ""}
                      . No additional note was attached.
                    </p>
                  </div>
                ) : (
                  <div className="rfb-waiting-note">
                    Waiting for LGU / Admin staff review. Status updates and replies will appear
                    here once staff responds.
                  </div>
                )}
              </div>
            </div>
          ) : (
            <div className="rfb-history-list">
              {myFeedbackQuery.isLoading ? (
                <p className="rfb-empty-state">Loading your submissions...</p>
              ) : myFeedbackQuery.isError ? (
                <div className="rfb-error" role="alert">
                  Could not load your feedback history.
                </div>
              ) : submissions.length === 0 ? (
                <div className="rfb-empty-state">
                  <p>You haven&apos;t sent any feedback yet.</p>
                  <button
                    type="button"
                    className="rfb-btn rfb-btn-primary"
                    onClick={() => setActiveTab("submit")}
                  >
                    Send your first feedback
                  </button>
                </div>
              ) : (
                submissions.map((item) => {
                  const statusMeta = getFeedbackStatusMeta(item.status);
                  const isFocused = focusedFeedbackId != null && String(item.id) === String(focusedFeedbackId);
                  return (
                    <button
                      key={item.id}
                      type="button"
                      className={`rfb-history-card ${isFocused ? "is-focused" : ""}`}
                      onClick={() => setSelectedSubmissionId(String(item.id))}
                    >
                      <div className="rfb-history-top">
                        <span className="rfb-category-badge">
                          {getFeedbackCategoryLabel(item.category)}
                        </span>
                        <span className={`rfb-status-pill is-${item.status || "new"}`}>
                          {statusMeta.label}
                        </span>
                      </div>

                      <div className="rfb-history-meta">
                        <span>{formatFeedbackLocation(item)}</span>
                        <span className="rfb-history-time">
                          <FontAwesomeIcon icon={faClock} aria-hidden="true" />{" "}
                          {item.created_at ? formatManilaDateTime(item.created_at) : ""}
                        </span>
                      </div>

                      {Array.isArray(item.needs) && item.needs.length > 0 && (
                        <div className="rfb-history-needs">
                          {item.needs.slice(0, 4).map((need) => (
                            <span key={need} className="rfb-history-need-tag">
                              {getFeedbackNeedLabel(need)}
                            </span>
                          ))}
                          {item.needs.length > 4 && (
                            <span className="rfb-history-need-tag">+{item.needs.length - 4}</span>
                          )}
                        </div>
                      )}

                      {item.rating != null && (
                        <div className="rfb-history-rating" aria-label={`Rated ${item.rating} out of 5`}>
                          {[1, 2, 3, 4, 5].map((star) => (
                            <FontAwesomeIcon
                              key={star}
                              icon={faStar}
                              className={star <= item.rating ? "is-filled" : ""}
                            />
                          ))}
                        </div>
                      )}

                      <p className="rfb-history-message is-clamped">{item.message}</p>

                      <div className="rfb-history-card-footer">
                        {item.staff_response ? (
                          <span className="rfb-reply-indicator is-replied">
                            <FontAwesomeIcon icon={faReply} aria-hidden="true" />
                            <span>Staff replied</span>
                          </span>
                        ) : item.status !== "new" ? (
                          <span className="rfb-reply-indicator is-updated">
                            <span>Status: {statusMeta.label}</span>
                          </span>
                        ) : (
                          <span className="rfb-reply-indicator">
                            <span>Waiting for staff review</span>
                          </span>
                        )}
                        <span className="rfb-view-details-link">
                          <span>View details</span>
                          <FontAwesomeIcon icon={faChevronRight} aria-hidden="true" />
                        </span>
                      </div>
                    </button>
                  );
                })
              )}
            </div>
          )}
        </div>
      </div>
    </PublicMapDialogShell>
  );
}
