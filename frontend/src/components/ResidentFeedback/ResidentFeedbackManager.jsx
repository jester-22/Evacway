import { useEffect, useMemo, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import {
  AlertTriangle,
  Building2,
  CheckCircle2,
  ChevronRight,
  Clock,
  Download,
  Eye,
  Layers,
  MessageSquare,
  MessageSquareText,
  Phone,
  Reply,
  Search,
  Star,
  X,
} from "lucide-react";
import { api } from "../../services/api";
import { queryKeys, useResidentFeedback } from "../../hooks/useEvacuationQueries";
import { FEEDBACK_UPDATED_EVENT } from "../../utils/notificationSync";
import { formatManilaDateTime } from "../../utils/dateTime";
import {
  FEEDBACK_CATEGORIES,
  formatFeedbackLocation,
  formatRoomLabel,
  getFeedbackCategoryLabel,
  getFeedbackNeedLabel,
  getFeedbackStatusMeta,
  sortResidentFeedback,
} from "../../utils/residentFeedback";
import { MobileFilterButton, Pagination, StatCard, StatusPill } from "../ui";
import "./ResidentFeedbackManager.css";

const STATUS_OPTIONS = [
  { value: "new", label: "New" },
  { value: "reviewed", label: "Reviewed" },
  { value: "addressed", label: "Addressed" },
];

function getInitials(name = "") {
  const parts = String(name || "")
    .trim()
    .split(/\s+/)
    .filter(Boolean);
  if (parts.length === 0) return "?";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return `${parts[0][0]}${parts[parts.length - 1][0]}`.toUpperCase();
}

export default function ResidentFeedbackManager({
  centers = null,
  focusedFeedbackId = null,
}) {
  return (
    <ResidentFeedbackManagerContent
      key={focusedFeedbackId != null ? `focus-${focusedFeedbackId}` : "default"}
      centers={centers}
      focusedFeedbackId={focusedFeedbackId}
    />
  );
}

function ResidentFeedbackManagerContent({
  centers = null,
  focusedFeedbackId = null,
}) {
  const queryClient = useQueryClient();
  const [statusFilter, setStatusFilter] = useState("all");
  const [categoryFilter, setCategoryFilter] = useState("");
  const [centerFilter, setCenterFilter] = useState("");
  const [searchInput, setSearchInput] = useState("");
  const [debouncedSearch, setDebouncedSearch] = useState("");
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(10);

  // Popup modal only opens when a row is clicked (or deep-linked via notification)
  const [openModalId, setOpenModalId] = useState(
    focusedFeedbackId != null ? Number(focusedFeedbackId) : null,
  );
  const [draftEdit, setDraftEdit] = useState(null);
  const [saving, setSaving] = useState(false);
  const [saveError, setSaveError] = useState("");
  const [exporting, setExporting] = useState(false);
  const [toast, setToast] = useState(null);

  useEffect(() => {
    const timer = window.setTimeout(() => {
      setDebouncedSearch(searchInput.trim());
    }, 220);
    return () => window.clearTimeout(timer);
  }, [searchInput]);

  useEffect(() => {
    if (!toast) return undefined;
    const timer = window.setTimeout(() => setToast(null), 3800);
    return () => window.clearTimeout(timer);
  }, [toast]);

  const queryFilters = useMemo(() => {
    const params = {};
    if (statusFilter && statusFilter !== "all") params.status = statusFilter;
    if (categoryFilter) params.category = categoryFilter;
    if (centerFilter) params.center_id = centerFilter;
    if (debouncedSearch) params.search = debouncedSearch;
    return params;
  }, [statusFilter, categoryFilter, centerFilter, debouncedSearch]);

  const feedbackQuery = useResidentFeedback(queryFilters);
  const items = useMemo(
    () => sortResidentFeedback(feedbackQuery.data?.feedback || []),
    [feedbackQuery.data],
  );
  const totalPages = Math.max(1, Math.ceil(items.length / pageSize));
  const safePage = Math.min(Math.max(1, page), totalPages);
  const paginatedItems = useMemo(() => {
    const start = (safePage - 1) * pageSize;
    return items.slice(start, start + pageSize);
  }, [items, safePage, pageSize]);
  const counts = feedbackQuery.data?.counts || {
    total: 0,
    new: 0,
    reviewed: 0,
    addressed: 0,
    open_needs: 0,
  };

  const centerOptions = useMemo(() => {
    const features = Array.isArray(centers?.features) ? centers.features : [];
    return features
      .map((feature) => ({
        id: String(feature?.properties?.id ?? feature?.id ?? ""),
        name: feature?.properties?.name || "Unnamed center",
      }))
      .filter((item) => item.id)
      .sort((a, b) => a.name.localeCompare(b.name));
  }, [centers]);

  const activeItem = useMemo(() => {
    if (openModalId == null) return null;
    return items.find((item) => Number(item.id) === Number(openModalId)) || null;
  }, [items, openModalId]);

  const draftStatus =
    activeItem && draftEdit?.id === activeItem.id
      ? draftEdit.status
      : activeItem?.status || "new";
  const draftResponse =
    activeItem && draftEdit?.id === activeItem.id
      ? draftEdit.response
      : activeItem?.staff_response || "";

  // Clear notification for the opened feedback entry
  useEffect(() => {
    if (!activeItem?.id) return;
    api.clearNotificationsByResource("resident_feedback", activeItem.id)
      .then(() => queryClient.invalidateQueries({ queryKey: queryKeys.notifications }))
      .catch(() => {});
  }, [activeItem?.id, queryClient]);

  // Close popup modal on Escape
  useEffect(() => {
    if (openModalId == null) return undefined;
    function onKeyDown(event) {
      if (event.key === "Escape" && !saving) {
        setOpenModalId(null);
        setSaveError("");
      }
    }
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [openModalId, saving]);

  function openDetails(id) {
    setOpenModalId(Number(id));
    setSaveError("");
  }

  function closeDetails() {
    if (saving) return;
    setOpenModalId(null);
    setSaveError("");
  }

  function updateDraft(patch) {
    if (!activeItem) return;
    setDraftEdit({
      id: activeItem.id,
      status: patch.status !== undefined ? patch.status : draftStatus,
      response: patch.response !== undefined ? patch.response : draftResponse,
    });
  }

  const hasChanges = Boolean(
    activeItem &&
    (draftStatus !== activeItem.status ||
      draftResponse.trim() !== (activeItem.staff_response || "").trim()),
  );

  async function handleSaveUpdate(event) {
    event.preventDefault();
    if (!activeItem || saving) return;
    setSaving(true);
    setSaveError("");
    try {
      const result = await api.updateResidentFeedback(activeItem.id, {
        status: draftStatus,
        staff_response: draftResponse.trim(),
      });
      await queryClient.invalidateQueries({ queryKey: ["resident-feedback"] });
      await queryClient.invalidateQueries({ queryKey: queryKeys.notifications });
      setDraftEdit(null);
      setOpenModalId(null);
      window.dispatchEvent(new CustomEvent(FEEDBACK_UPDATED_EVENT));
      setToast({
        type: "success",
        message: result?.message || "Feedback updated and resident notified.",
      });
    } catch (err) {
      setSaveError(err?.message || "Could not update feedback right now.");
    } finally {
      setSaving(false);
    }
  }

  async function handleExportCsv() {
    if (exporting) return;
    setExporting(true);
    try {
      const blob = await api.exportResidentFeedback(queryFilters);
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = `resident_feedback_${new Date().toISOString().slice(0, 10)}.csv`;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
      setToast({ type: "success", message: "Feedback CSV exported." });
    } catch (err) {
      setToast({ type: "error", message: err?.message || "Failed to export CSV." });
    } finally {
      setExporting(false);
    }
  }

  const mobileFilterCount = (categoryFilter ? 1 : 0) + (centerFilter ? 1 : 0);
  const hasActiveFilters = Boolean(
    statusFilter !== "all" || categoryFilter || centerFilter || debouncedSearch,
  );

  function clearAllFilters() {
    setStatusFilter("all");
    setCategoryFilter("");
    setCenterFilter("");
    setSearchInput("");
    setDebouncedSearch("");
    setPage(1);
  }

  return (
    <div className="rfm-page">
      {toast && (
        <div
          className={`rfm-toast ${toast.type === "error" ? "is-error" : "is-success"}`}
          role="status"
          aria-live="polite"
        >
          {toast.type === "error" ? (
            <AlertTriangle size={16} className="rfm-toast-icon" aria-hidden="true" />
          ) : (
            <CheckCircle2 size={16} className="rfm-toast-icon" aria-hidden="true" />
          )}
          <span className="rfm-toast-message">{toast.message}</span>
          <button
            type="button"
            className="rfm-toast-close"
            onClick={() => setToast(null)}
            aria-label="Dismiss notification"
          >
            <X size={15} />
          </button>
        </div>
      )}

      <div className="rfm-container">
        <header className="rfm-header">
          <div className="rfm-header-copy">
            <h1 className="rfm-title">Resident Feedback</h1>
            <p className="rfm-subtitle">
              Review resident experiences, shelter conditions, and supply requests. Click any submission to view details and reply.
            </p>
          </div>
          <div className="rfm-header-actions">
            <button
              type="button"
              className="rfm-export-btn"
              onClick={handleExportCsv}
              disabled={exporting || feedbackQuery.isLoading}
            >
              <Download size={15} aria-hidden="true" />
              <span>{exporting ? "Exporting..." : "Export CSV"}</span>
            </button>
          </div>
        </header>

        <section className="rfm-stats-grid" aria-label="Filter feedback by status">
          <StatCard
            icon={Layers}
            iconTone="primary"
            label="All"
            value={counts.total}
            showProgress={false}
            helper={
              counts.open_needs > 0
                ? `${counts.open_needs} open need request${counts.open_needs === 1 ? "" : "s"}`
                : "Every feedback record"
            }
            active={statusFilter === "all"}
            onClick={() => {
              setStatusFilter("all");
              setPage(1);
            }}
          />
          <StatCard
            icon={Clock}
            iconTone="warn"
            tint="warn"
            label="New"
            value={counts.new}
            showProgress={false}
            helper="Awaiting staff review"
            active={statusFilter === "new"}
            onClick={() => {
              setStatusFilter("new");
              setPage(1);
            }}
          />
          <StatCard
            icon={Eye}
            iconTone="primary"
            label="Reviewed"
            value={counts.reviewed}
            showProgress={false}
            helper="Acknowledged / in progress"
            active={statusFilter === "reviewed"}
            onClick={() => {
              setStatusFilter("reviewed");
              setPage(1);
            }}
          />
          <StatCard
            icon={CheckCircle2}
            iconTone="success"
            tint="success"
            label="Addressed"
            value={counts.addressed}
            showProgress={false}
            helper="Resolved with resident"
            active={statusFilter === "addressed"}
            onClick={() => {
              setStatusFilter("addressed");
              setPage(1);
            }}
          />
        </section>

        <section className="rfm-table-card" aria-label="Resident feedback list">
          <div className="rfm-toolbar">
            <div className="rfm-search-wrap">
              <Search size={15} className="rfm-search-icon" aria-hidden="true" />
              <input
                type="search"
                className="rfm-search-input"
                value={searchInput}
                onChange={(event) => {
                  setSearchInput(event.target.value);
                  setPage(1);
                }}
                placeholder="Search resident, barangay, center, building, or message..."
                aria-label="Search resident feedback"
              />
            </div>

            <MobileFilterButton
              activeCount={mobileFilterCount}
              title="Filter resident feedback"
              onReset={() => {
                setCategoryFilter("");
                setCenterFilter("");
                setPage(1);
              }}
            >
              <label className="ui-mobile-filter-field">
                <span className="ui-mobile-filter-field__label">Category</span>
                <select
                  value={categoryFilter}
                  onChange={(event) => {
                    setCategoryFilter(event.target.value);
                    setPage(1);
                  }}
                  aria-label="Filter by category"
                >
                  <option value="">All categories</option>
                  {FEEDBACK_CATEGORIES.map((cat) => (
                    <option key={cat.value} value={cat.value}>
                      {cat.label}
                    </option>
                  ))}
                </select>
              </label>

              <label className="ui-mobile-filter-field">
                <span className="ui-mobile-filter-field__label">Evacuation center</span>
                <select
                  value={centerFilter}
                  onChange={(event) => {
                    setCenterFilter(event.target.value);
                    setPage(1);
                  }}
                  aria-label="Filter by evacuation center"
                >
                  <option value="">All evacuation centers</option>
                  <option value="general">General (no center)</option>
                  {centerOptions.map((center) => (
                    <option key={center.id} value={center.id}>
                      {center.name}
                    </option>
                  ))}
                </select>
              </label>
            </MobileFilterButton>

            <div className="rfm-toolbar-filters">
              <select
                className="rfm-select"
                value={categoryFilter}
                onChange={(event) => {
                  setCategoryFilter(event.target.value);
                  setPage(1);
                }}
                aria-label="Filter by category"
              >
                <option value="">All categories</option>
                {FEEDBACK_CATEGORIES.map((cat) => (
                  <option key={cat.value} value={cat.value}>
                    {cat.label}
                  </option>
                ))}
              </select>

              <select
                className="rfm-select"
                value={centerFilter}
                onChange={(event) => {
                  setCenterFilter(event.target.value);
                  setPage(1);
                }}
                aria-label="Filter by evacuation center"
              >
                <option value="">All evacuation centers</option>
                <option value="general">General (no center)</option>
                {centerOptions.map((center) => (
                  <option key={center.id} value={center.id}>
                    {center.name}
                  </option>
                ))}
              </select>

              {hasActiveFilters && (
                <button
                  type="button"
                  className="rfm-reset-btn"
                  onClick={clearAllFilters}
                >
                  Clear filters
                </button>
              )}
            </div>
          </div>

          {feedbackQuery.isLoading ? (
            <div className="rfm-empty-state">Loading resident feedback...</div>
          ) : feedbackQuery.isError ? (
            <div className="rfm-empty-state is-error">
              <AlertTriangle size={24} aria-hidden="true" />
              <strong>Could not load resident feedback</strong>
              <p>{feedbackQuery.error?.message || "Please try again in a moment."}</p>
            </div>
          ) : items.length === 0 ? (
            <div className="rfm-empty-state">
              <MessageSquare size={28} className="rfm-empty-icon" aria-hidden="true" />
              <strong>No feedback submissions found</strong>
              <p>
                {hasActiveFilters
                  ? "No entries match your active filters. Try adjusting or clearing them."
                  : "Submissions sent by signed-in residents will appear here automatically."}
              </p>
            </div>
          ) : (
            <div className="rfm-table-wrap">
              <table className="rfm-table">
                <thead>
                  <tr>
                    <th scope="col">Resident</th>
                    <th scope="col">Category &amp; Needs</th>
                    <th scope="col">Location</th>
                    <th scope="col">Message</th>
                    <th scope="col">Status</th>
                    <th scope="col" className="is-right">Submitted</th>
                  </tr>
                </thead>
                <tbody>
                  {paginatedItems.map((item) => {
                    const statusMeta = getFeedbackStatusMeta(item.status);
                    const needs = Array.isArray(item.needs) ? item.needs : [];
                    const locationText = formatFeedbackLocation(item);
                    const isNew = item.status === "new";
                    return (
                      <tr
                        key={item.id}
                        className={`rfm-row ${isNew ? "is-new-row" : ""}`}
                        onClick={() => openDetails(item.id)}
                        onKeyDown={(event) => {
                          if (event.key === "Enter" || event.key === " ") {
                            event.preventDefault();
                            openDetails(item.id);
                          }
                        }}
                        tabIndex={0}
                        role="button"
                        aria-label={`View feedback from ${item.resident_name || "Resident"}`}
                      >
                        <td className="rfm-td-resident" data-label="Resident">
                          <div className="rfm-resident-cell">
                            <span className="rfm-avatar" aria-hidden="true">
                              {getInitials(item.resident_name)}
                            </span>
                            <div className="rfm-resident-copy">
                              <strong className="rfm-resident-name">
                                {item.resident_name || "Resident"}
                              </strong>
                              <span className="rfm-resident-sub">
                                {item.barangay_name ? `Brgy. ${item.barangay_name}` : "Barangay not set"}
                              </span>
                            </div>
                          </div>
                        </td>

                        <td className="rfm-td-category" data-label="Category & Needs">
                          <div className="rfm-cat-cell">
                            <div className="rfm-cat-top">
                              <span className="rfm-category-pill">
                                {getFeedbackCategoryLabel(item.category)}
                              </span>
                              {item.rating != null && (
                                <span className="rfm-rating-pill" title={`${item.rating} out of 5 stars`}>
                                  <Star size={11} fill="currentColor" aria-hidden="true" />
                                  {item.rating}/5
                                </span>
                              )}
                            </div>
                            {needs.length > 0 && (
                              <div className="rfm-needs-inline">
                                {needs.slice(0, 2).map((need) => (
                                  <span key={need} className="rfm-need-chip">
                                    {getFeedbackNeedLabel(need)}
                                  </span>
                                ))}
                                {needs.length > 2 && (
                                  <span className="rfm-need-chip is-more">+{needs.length - 2}</span>
                                )}
                              </div>
                            )}
                          </div>
                        </td>

                        <td className="rfm-td-location" data-label="Location">
                          <div className="rfm-location-cell">
                            <Building2 size={14} className="rfm-loc-icon" aria-hidden="true" />
                            <span>{locationText}</span>
                          </div>
                        </td>

                        <td className="rfm-td-message" data-label="Message">
                          <div className="rfm-message-cell">
                            <p className="rfm-message-snippet">{item.message}</p>
                            {item.staff_response && (
                              <span className="rfm-replied-tag">
                                <Reply size={11} aria-hidden="true" />
                                Staff replied
                              </span>
                            )}
                          </div>
                        </td>

                        <td className="rfm-td-status" data-label="Status">
                          <StatusPill variant={statusMeta.variant} label={statusMeta.label} />
                        </td>

                        <td className="rfm-td-time is-right" data-label="Submitted">
                          <div className="rfm-time-cell">
                            <span>{formatManilaDateTime(item.created_at)}</span>
                            <ChevronRight size={16} className="rfm-row-chevron" aria-hidden="true" />
                          </div>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
          )}

          {!feedbackQuery.isLoading && !feedbackQuery.isError && items.length > 0 && (
            <footer className="rfm-table-footer" aria-label="Pagination">
              <span className="rfm-footer-info">
                Showing <strong>{(safePage - 1) * pageSize + 1}</strong> to{" "}
                <strong>{Math.min(safePage * pageSize, items.length)}</strong> of{" "}
                <strong>{items.length}</strong>
              </span>

              <div className="rfm-footer-controls">
                <label className="rfm-rows-per-page">
                  <span>Rows per page</span>
                  <select
                    className="rfm-rows-select"
                    value={pageSize}
                    onChange={(event) => {
                      setPageSize(Number(event.target.value));
                      setPage(1);
                    }}
                    aria-label="Rows per page"
                  >
                    <option value={10}>10</option>
                    <option value={25}>25</option>
                    <option value={50}>50</option>
                  </select>
                </label>

                <Pagination
                  currentPage={safePage}
                  totalPages={totalPages}
                  onPageChange={setPage}
                />
              </div>
            </footer>
          )}
        </section>
      </div>

      {/* Click-to-open Feedback Detail & Response Popup Modal */}
      {activeItem && (
        <div
          className="rfm-modal-overlay"
          role="presentation"
          onClick={closeDetails}
        >
          <div
            className="rfm-modal"
            role="dialog"
            aria-modal="true"
            aria-labelledby="rfm-modal-title"
            onClick={(event) => event.stopPropagation()}
          >
            <div className="rfm-modal-header">
              <div className="rfm-modal-title-group">
                <div className="rfm-modal-icon" aria-hidden="true">
                  <MessageSquareText size={18} />
                </div>
                <div>
                  <div className="rfm-modal-badges">
                    <span className="rfm-category-pill">
                      {getFeedbackCategoryLabel(activeItem.category)}
                    </span>
                    <StatusPill
                      variant={getFeedbackStatusMeta(activeItem.status).variant}
                      label={getFeedbackStatusMeta(activeItem.status).label}
                    />
                    {activeItem.rating != null && (
                      <span className="rfm-rating-pill">
                        <Star size={11} fill="currentColor" aria-hidden="true" />
                        {activeItem.rating} / 5
                      </span>
                    )}
                  </div>
                  <h2 id="rfm-modal-title" className="rfm-modal-title">
                    {activeItem.resident_name || "Resident"}
                  </h2>
                  <div className="rfm-modal-submeta">
                    <span>#{activeItem.id}</span>
                    <span>• Submitted {formatManilaDateTime(activeItem.created_at)}</span>
                    {activeItem.barangay_name && <span>• Brgy. {activeItem.barangay_name}</span>}
                    {activeItem.contact_number && (
                      <span className="rfm-modal-phone">
                        • <Phone size={12} aria-hidden="true" /> {activeItem.contact_number}
                      </span>
                    )}
                  </div>
                </div>
              </div>

              <button
                type="button"
                className="rfm-modal-close"
                onClick={closeDetails}
                aria-label="Close details"
                disabled={saving}
              >
                <X size={18} />
              </button>
            </div>

            <div className="rfm-modal-body">
              <div className="rfm-detail-info-grid">
                <div className="rfm-info-box">
                  <span className="rfm-info-label">Evacuation Center</span>
                  <strong>{activeItem.center_name || "General / Not specified"}</strong>
                </div>
                <div className="rfm-info-box">
                  <span className="rfm-info-label">Building</span>
                  <strong>{activeItem.building_name || "Not applicable / Not specified"}</strong>
                </div>
                <div className="rfm-info-box">
                  <span className="rfm-info-label">Assigned Room</span>
                  <strong>
                    {activeItem.room_number ? formatRoomLabel(activeItem.room_number) : "None"}
                  </strong>
                </div>
              </div>

              {Array.isArray(activeItem.needs) && activeItem.needs.length > 0 && (
                <div className="rfm-detail-section">
                  <h3>Reported Needs</h3>
                  <div className="rfm-detail-needs">
                    {activeItem.needs.map((need) => (
                      <span key={need} className="rfm-need-chip is-large">
                        {getFeedbackNeedLabel(need)}
                      </span>
                    ))}
                  </div>
                </div>
              )}

              <div className="rfm-detail-section">
                <h3>Resident Message</h3>
                <div className="rfm-message-box">{activeItem.message}</div>
              </div>

              <form id="rfm-action-form" className="rfm-action-form" onSubmit={handleSaveUpdate}>
                <div className="rfm-action-row">
                  <label className="rfm-field-label">Status</label>
                  <div className="rfm-status-selector" role="radiogroup" aria-label="Feedback status">
                    {STATUS_OPTIONS.map((opt) => (
                      <button
                        key={opt.value}
                        type="button"
                        role="radio"
                        aria-checked={draftStatus === opt.value}
                        className={`rfm-status-option is-${opt.value} ${draftStatus === opt.value ? "is-selected" : ""}`}
                        onClick={() => updateDraft({ status: opt.value })}
                      >
                        {opt.label}
                      </button>
                    ))}
                  </div>
                </div>

                <div className="rfm-action-row">
                  <div className="rfm-label-row">
                    <label className="rfm-field-label" htmlFor="rfm-staff-response">
                      Response note to resident <span className="rfm-optional">(optional)</span>
                    </label>
                    <span className="rfm-char-count">{draftResponse.length}/1000</span>
                  </div>
                  <textarea
                    id="rfm-staff-response"
                    className="rfm-textarea"
                    rows={3}
                    maxLength={1000}
                    value={draftResponse}
                    onChange={(event) => updateDraft({ response: event.target.value })}
                    placeholder="Share an update with the resident (e.g., Drinking water and medicine are being delivered to your building)..."
                  />
                  <span className="rfm-field-hint">
                    Sent to the resident&apos;s notifications and shown under My Submissions.
                  </span>
                </div>

                {saveError && (
                  <div className="rfm-error-banner" role="alert">
                    <AlertTriangle size={15} aria-hidden="true" />
                    <span>{saveError}</span>
                  </div>
                )}
              </form>
            </div>

            <div className="rfm-modal-footer">
              <div className="rfm-audit-note">
                {activeItem.handled_at ? (
                  <>
                    Last updated by <strong>{activeItem.handled_by_name || "Staff"}</strong> ·{" "}
                    {formatManilaDateTime(activeItem.handled_at)}
                  </>
                ) : (
                  "Not yet reviewed by staff."
                )}
              </div>
              <div className="rfm-modal-actions">
                <button
                  type="button"
                  className="rfm-cancel-btn"
                  onClick={closeDetails}
                  disabled={saving}
                >
                  Close
                </button>
                <button
                  type="submit"
                  form="rfm-action-form"
                  className="rfm-save-btn"
                  disabled={saving || !hasChanges}
                >
                  {saving ? "Saving..." : "Save Update"}
                </button>
              </div>
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
