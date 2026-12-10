import { useEffect, useRef, useState, useCallback } from "react";
import { createPortal } from "react-dom";
import { FontAwesomeIcon } from "@fortawesome/react-fontawesome";
import {
  faBell,
  faBellSlash,
  faCheck,
  faCircleCheck,
  faCommentDots,
  faTriangleExclamation,
  faUserPlus,
  faLifeRing,
  faVolumeHigh,
  faVolumeXmark,
  faXmark,
  faSpinner,
} from "@fortawesome/free-solid-svg-icons";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "../../services/api";
import { useAuth } from "../../context/AuthContext";
import { queryKeys, useNotifications } from "../../hooks/useEvacuationQueries";
import {
  getAlertSoundKind,
  getBatchAlertSoundKind,
  isAlertSoundMuted,
  playAlertSound,
  setAlertSoundMuted,
  unlockAlertAudio,
} from "../../utils/alertSound";
import {
  markNotificationsSynced,
  syncNotificationsToQueries,
} from "../../utils/notificationSync";
import { formatManilaDateTime } from "../../utils/dateTime";
import "./NotificationCenter.css";

function decodeVapidKey(value) {
  const padding = "=".repeat((4 - (value.length % 4)) % 4);
  const base64 = (value + padding).replace(/-/g, "+").replace(/_/g, "/");
  return Uint8Array.from(window.atob(base64), (character) => character.charCodeAt(0));
}

async function getOrRegisterServiceWorker() {
  if (!("serviceWorker" in navigator)) return null;
  let reg = await navigator.serviceWorker.getRegistration();
  if (!reg) {
    reg = await navigator.serviceWorker.register("/sw.js");
  }
  if (reg.active) return reg;

  return new Promise((resolve) => {
    const timer = setTimeout(() => resolve(reg), 1500);
    navigator.serviceWorker.ready.then((readyReg) => {
      clearTimeout(timer);
      resolve(readyReg);
    }).catch(() => {
      clearTimeout(timer);
      resolve(reg);
    });
  });
}

function formatPushActivationError(error) {
  const message = String(error?.message || "");
  if (error?.name === "AbortError" || /push service error/i.test(message)) {
    const isBrave = typeof navigator !== "undefined" && Boolean(navigator.brave);
    if (isBrave) {
      return 'Brave blocks push messaging by default. Open brave://settings/privacy, enable "Use Google services for push messaging", relaunch Brave, and try again.';
    }
    return 'Browser push service failed. If using Brave, open brave://settings/privacy and enable "Use Google services for push messaging", then relaunch.';
  }
  return message || "Failed to activate push notifications.";
}

const PUSH_DISMISSED_KEY = "evacway_push_prompt_dismissed";

export default function NotificationCenter({ onSelect, audience = "staff" }) {
  const { user } = useAuth();
  const isResidentAudience = audience === "resident";
  const residentPushPreferenceKey =
    isResidentAudience && user?.id != null
      ? `evacway_resident_push_enabled:${user.id}`
      : null;
  const rememberResidentPushPreference = useCallback((enabled) => {
    if (!residentPushPreferenceKey) return;
    try {
      localStorage.setItem(residentPushPreferenceKey, enabled ? "true" : "false");
    } catch {
      // Ignore storage errors; the subscription API remains authoritative.
    }
  }, [residentPushPreferenceKey]);
  const bellRef = useRef(null);
  const queryClient = useQueryClient();
  const notificationsQuery = useNotifications(
    isResidentAudience ? { retry: false } : {}
  );
  const refetchNotifications = notificationsQuery.refetch;
  const allNotifications = notificationsQuery.data?.notifications || [];
  const notifications = isResidentAudience
    ? allNotifications.filter((item) => (
      (
        item.resource_type === "evacuation_operation" &&
        ["evacuation_opened", "evacuation_extended", "evacuation_closed"].includes(item.event_type)
      ) || (
        item.resource_type === "resident_feedback" &&
        item.event_type === "feedback_updated"
      )
    ))
    : allNotifications;
  const unreadCount = isResidentAudience
    ? notifications.filter((item) => !item.is_read).length
    : notificationsQuery.data?.unread_count || 0;
  const [open, setOpen] = useState(false);
  const [subscription, setSubscription] = useState(null);
  const [residentPushSupported, setResidentPushSupported] = useState(false);
  const [pushState, setPushState] = useState("checking"); // 'checking' | 'active' | 'inactive' | 'denied' | 'unsupported'
  const [pushMessage, setPushMessage] = useState("");
  const [pushBusy, setPushBusy] = useState(false);
  const residentPushCanDisable =
    pushState === "active" || (pushState === "denied" && Boolean(subscription));
  const [panelPosition, setPanelPosition] = useState(null);
  const [residentCheckDelayed, setResidentCheckDelayed] = useState(false);
  const [residentReminderDismissed, setResidentReminderDismissed] = useState(false);
  const residentReminderDialogRef = useRef(null);
  const residentPushSyncInFlightRef = useRef(false);
  const [justActivated, setJustActivated] = useState(false);
  const [pushDismissed, setPushDismissed] = useState(() => {
    try {
      return sessionStorage.getItem(PUSH_DISMISSED_KEY) === "true";
    } catch {
      return false;
    }
  });
  const [soundMuted, setSoundMuted] = useState(() => isAlertSoundMuted());
  const seenIdsRef = useRef(null);
  const soundPlayedIdsRef = useRef(new Set());

  // Unlock Web Audio API on the first user interaction so polled/push alerts can play automatically
  useEffect(() => {
    function handleFirstGesture() {
      if (unlockAlertAudio()) {
        window.removeEventListener("pointerdown", handleFirstGesture);
        window.removeEventListener("keydown", handleFirstGesture);
        window.removeEventListener("touchstart", handleFirstGesture);
      }
    }

    window.addEventListener("pointerdown", handleFirstGesture, { passive: true });
    window.addEventListener("keydown", handleFirstGesture, { passive: true });
    window.addEventListener("touchstart", handleFirstGesture, { passive: true });
    return () => {
      window.removeEventListener("pointerdown", handleFirstGesture);
      window.removeEventListener("keydown", handleFirstGesture);
      window.removeEventListener("touchstart", handleFirstGesture);
    };
  }, []);

  // React immediately when the service worker receives a push notification
  useEffect(() => {
    if (!("serviceWorker" in navigator)) return undefined;

    function handleSwMessage(event) {
      const payload = event.data;
      if (!payload || payload.type !== "evacway-push-notification") return;

      if (!isResidentAudience) {
        const alertKind = getAlertSoundKind(payload);
        const notifId = payload.notificationId;
        if (alertKind && (!notifId || !soundPlayedIdsRef.current.has(notifId))) {
          if (notifId) soundPlayedIdsRef.current.add(notifId);
          playAlertSound(alertKind);
        }
        syncNotificationsToQueries(queryClient, [payload]);
      }
      refetchNotifications();
    }

    navigator.serviceWorker.addEventListener("message", handleSwMessage);
    return () => navigator.serviceWorker.removeEventListener("message", handleSwMessage);
  }, [isResidentAudience, queryClient, refetchNotifications]);

  useEffect(() => {
    if (isResidentAudience) return;
    if (!notificationsQuery.isSuccess) return;
    const currentIds = new Set(notifications.map((item) => item.id));
    if (seenIdsRef.current === null) {
      seenIdsRef.current = currentIds;
      currentIds.forEach((id) => soundPlayedIdsRef.current.add(id));
      markNotificationsSynced(notifications);
      return;
    }
    const newlyArrived = notifications.filter(
      (item) => !seenIdsRef.current.has(item.id)
    );
    seenIdsRef.current = currentIds;

    if (newlyArrived.length > 0) {
      const unplayedAlerts = newlyArrived.filter(
        (item) => !soundPlayedIdsRef.current.has(item.id)
      );
      newlyArrived.forEach((item) => soundPlayedIdsRef.current.add(item.id));
      const alertKind = getBatchAlertSoundKind(unplayedAlerts);
      if (alertKind) {
        playAlertSound(alertKind);
      }
      syncNotificationsToQueries(queryClient, newlyArrived);
    }

    if (
      newlyArrived.length > 0 &&
      "Notification" in window &&
      Notification.permission === "granted" &&
      pushState === "active"
    ) {
      newlyArrived.forEach((item) => {
        try {
          const browserNotif = new Notification(item.title || "EvacWay Notification", {
            body: item.message || "",
            tag: `evacway-notif-${item.id}`,
          });
          browserNotif.onclick = () => {
            window.focus();
            handleSelect(item);
            browserNotif.close();
          };
        } catch {
          // Ignore browser notification errors
        }
      });
    }
  }, [isResidentAudience, notifications, notificationsQuery.isSuccess]);

  useEffect(() => {
    function refreshWhenVisible() {
      if (document.visibilityState === "visible") refetchNotifications();
    }

    document.addEventListener("visibilitychange", refreshWhenVisible);
    return () => document.removeEventListener("visibilitychange", refreshWhenVisible);
  }, [refetchNotifications]);

  const syncResidentPushSubscriptionState = useCallback(async () => {
    if (residentPushSyncInFlightRef.current) return;
    residentPushSyncInFlightRef.current = true;
    setPushMessage("");
    const supportsBrowserPush = Boolean(
      window.isSecureContext &&
      "Notification" in window &&
      "serviceWorker" in navigator &&
      "PushManager" in window
    );
    if (!supportsBrowserPush) {
      setResidentPushSupported(false);
      setPushState("unsupported");
      setSubscription(null);
      residentPushSyncInFlightRef.current = false;
      return;
    }
    setResidentPushSupported(true);
    setPushState("checking");

    try {
      const config = await api.getVapidPublicKey();
      if (!config?.enabled || !config?.public_key) {
        setResidentPushSupported(false);
        setPushState("unsupported");
        return;
      }
      const permissionBlocked = Notification.permission === "denied";
      let explicitlyDisabled = false;
      try {
        explicitlyDisabled = residentPushPreferenceKey
          ? localStorage.getItem(residentPushPreferenceKey) === "false"
          : false;
      } catch {
        // Ignore storage errors and use the browser subscription state.
      }

      if (explicitlyDisabled) {
        setSubscription(null);
        setPushState(permissionBlocked ? "denied" : "inactive");
        return;
      }

      const registration = await getOrRegisterServiceWorker();
      if (!registration?.pushManager) {
        setSubscription(null);
        setPushState(permissionBlocked ? "denied" : "inactive");
        return;
      }

      const existing = await registration.pushManager.getSubscription();
      if (existing) {
        setSubscription(existing);
        if (permissionBlocked) {
          setPushState("denied");
          return;
        }

        if (Notification.permission !== "granted") {
          setPushState("inactive");
          return;
        }

        await api.savePushSubscription(existing.toJSON());
        rememberResidentPushPreference(true);
        setPushState("active");
        return;
      }

      setSubscription(null);
      if (permissionBlocked) {
        setPushState("denied");
        return;
      }

      if (Notification.permission === "granted") {
        const restored = await registration.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: decodeVapidKey(config.public_key),
        });
        await api.savePushSubscription(restored.toJSON());
        setSubscription(restored);
        rememberResidentPushPreference(true);
        setPushState("active");
        return;
      }

      setPushState("inactive");
    } catch (error) {
      setResidentPushSupported(true);
      setPushState(Notification.permission === "denied" ? "denied" : "inactive");
      setPushMessage(error.message || "Could not check evacuation alert settings.");
    } finally {
      residentPushSyncInFlightRef.current = false;
    }
  }, [rememberResidentPushPreference, residentPushPreferenceKey]);

  // Check push subscription status on mount and sync across components
  const syncPushSubscriptionState = useCallback(async () => {
    if (!("Notification" in window)) {
      setPushState("unsupported");
      return;
    }

    if (Notification.permission === "denied") {
      setPushState("denied");
      return;
    }

    let explicitlyDisabled = false;
    try {
      explicitlyDisabled = localStorage.getItem("evacway_push_enabled") === "false";
    } catch {
      // ignore storage errors
    }

    if (explicitlyDisabled) {
      setPushState("inactive");
      return;
    }

    if (Notification.permission === "granted") {
      setPushState("active");
    }

    if (!("serviceWorker" in navigator) || !("PushManager" in window)) {
      if (Notification.permission !== "granted") {
        setPushState("inactive");
      }
      return;
    }

    try {
      const registration = await getOrRegisterServiceWorker();
      if (!registration) {
        if (Notification.permission !== "granted") setPushState("inactive");
        return;
      }
      const existing = await registration.pushManager.getSubscription();

      if (existing) {
        setSubscription(existing);
        setPushState("active");
        api.savePushSubscription(existing.toJSON()).catch(() => { });
        return;
      }

      // If permission was already granted previously, try to auto-subscribe silently
      if (Notification.permission === "granted") {
        setPushState("active");
        try {
          const config = await api.getVapidPublicKey();
          if (config?.enabled && config?.public_key) {
            const created = await registration.pushManager.subscribe({
              userVisibleOnly: true,
              applicationServerKey: decodeVapidKey(config.public_key),
            });
            await api.savePushSubscription(created.toJSON());
            setSubscription(created);
          }
        } catch {
          // Browser Notification API remains active even if Web Push endpoint is unavailable
        }
        return;
      }

      setPushState("inactive");
    } catch {
      if (Notification.permission === "granted") {
        setPushState("active");
      } else {
        setPushState("inactive");
      }
    }
  }, []);

  useEffect(() => {
    if (isResidentAudience) syncResidentPushSubscriptionState();
    else syncPushSubscriptionState();
  }, [isResidentAudience, syncPushSubscriptionState, syncResidentPushSubscriptionState]);

  useEffect(() => {
    if (open) {
      if (isResidentAudience) syncResidentPushSubscriptionState();
      else syncPushSubscriptionState();
    }
  }, [isResidentAudience, open, syncPushSubscriptionState, syncResidentPushSubscriptionState]);

  useEffect(() => {
    function handlePushStatusChanged(event) {
      if (isResidentAudience) return;
      const nextStatus = event?.detail?.status;
      if (nextStatus) {
        setPushState(nextStatus);
        if (event.detail && "subscription" in event.detail) {
          setSubscription(event.detail.subscription || null);
        }
        if (nextStatus === "active") {
          setPushMessage("");
        }
      } else {
        syncPushSubscriptionState();
      }
    }
    window.addEventListener("evacway:push-status-changed", handlePushStatusChanged);
    return () => window.removeEventListener("evacway:push-status-changed", handlePushStatusChanged);
  }, [isResidentAudience, syncPushSubscriptionState]);

  // Allow & Activate Push Notifications (User Gesture)
  const handlePushEnable = useCallback(async () => {
    if (!("Notification" in window)) {
      setPushMessage("Push notifications are not supported by this browser.");
      setPushState("unsupported");
      return;
    }

    setPushBusy(true);
    setPushMessage("");

    try {
      // 1. Request browser permission on user click
      const permission = await Notification.requestPermission();
      if (permission !== "granted") {
        setPushState("denied");
        setPushMessage("Notification permission was not granted. You can allow it in browser site settings.");
        window.dispatchEvent(
          new CustomEvent("evacway:push-status-changed", {
            detail: { status: "denied", subscription: null },
          })
        );
        return;
      }

      try {
        localStorage.setItem("evacway_push_enabled", "true");
      } catch {
        // ignore storage errors
      }

      // 2. Try Service Worker + Web Push subscription (falls back cleanly to browser Notification API)
      let sub = null;
      try {
        if ("serviceWorker" in navigator && "PushManager" in window) {
          const registration = await getOrRegisterServiceWorker();
          if (registration) {
            sub = await registration.pushManager.getSubscription();
            if (!sub) {
              const config = await api.getVapidPublicKey();
              if (config?.enabled && config?.public_key) {
                sub = await registration.pushManager.subscribe({
                  userVisibleOnly: true,
                  applicationServerKey: decodeVapidKey(config.public_key),
                });
              }
            }
            if (sub) {
              await api.savePushSubscription(sub.toJSON());
            }
          }
        }
      } catch (swErr) {
        console.warn("Web Push subscription fallback to browser Notification API:", swErr);
      }

      setSubscription(sub);
      setPushState("active");
      setJustActivated(true);
      setPushMessage("✓ Push notifications successfully activated!");
      window.dispatchEvent(
        new CustomEvent("evacway:push-status-changed", {
          detail: { status: "active", subscription: sub },
        })
      );

      // Automatically hide success banner after 2.5 seconds
      setTimeout(() => {
        setJustActivated(false);
        setPushMessage("");
      }, 2500);
    } catch (error) {
      console.error("Push activation failed:", error);
      setPushMessage(formatPushActivationError(error));
    } finally {
      setPushBusy(false);
    }
  }, []);

  const handleResidentPushEnable = useCallback(async () => {
    setPushBusy(true);
    setPushMessage("");

    try {
      if (Notification.permission === "denied") {
        setPushState("denied");
        return;
      }

      if (Notification.permission !== "granted") {
        const permission = await Notification.requestPermission();
        if (permission !== "granted") {
          setPushState(permission === "denied" ? "denied" : "inactive");
          setPushMessage(
            permission === "denied"
              ? "Allow notifications in your browser settings to receive evacuation alerts."
              : "Notification permission was not granted."
          );
          return;
        }
      }

      const config = await api.getVapidPublicKey();
      if (!config?.enabled || !config?.public_key) {
        setResidentPushSupported(false);
        setPushState("unsupported");
        setPushMessage("Push alerts are not configured on the server.");
        return;
      }

      const registration = await getOrRegisterServiceWorker();
      if (!registration?.pushManager) {
        setResidentPushSupported(false);
        setPushState("unsupported");
        return;
      }

      let nextSubscription = await registration.pushManager.getSubscription();
      if (!nextSubscription) {
        nextSubscription = await registration.pushManager.subscribe({
          userVisibleOnly: true,
          applicationServerKey: decodeVapidKey(config.public_key),
        });
      }

      await api.savePushSubscription(nextSubscription.toJSON());
      setSubscription(nextSubscription);
      setResidentPushSupported(true);
      setResidentReminderDismissed(true);
      rememberResidentPushPreference(true);
      setPushState("active");
      setPushMessage("");
    } catch (error) {
      setPushState(Notification.permission === "denied" ? "denied" : "inactive");
      setPushMessage(formatPushActivationError(error));
    } finally {
      setPushBusy(false);
    }
  }, [rememberResidentPushPreference]);

  async function handleResidentPushDisable() {
    setPushBusy(true);
    setPushMessage("");
    try {
      const registration = await getOrRegisterServiceWorker();
      const currentSubscription = subscription || await registration?.pushManager?.getSubscription();
      if (!currentSubscription) {
        rememberResidentPushPreference(false);
        setSubscription(null);
        setPushState("inactive");
        return;
      }

      const result = await api.removePushSubscription(currentSubscription.endpoint);
      rememberResidentPushPreference(false);
      setResidentReminderDismissed(true);
      if (result.should_unsubscribe) {
        try {
          await currentSubscription.unsubscribe();
        } catch {
          // The resident account row is already removed.
        }
        setSubscription(null);
      } else {
        setSubscription(currentSubscription);
      }
      setPushState("inactive");
      setPushMessage("");
    } catch (error) {
      setPushMessage(error.message || "Could not turn off evacuation alerts.");
    } finally {
      setPushBusy(false);
    }
  }

  function handleResidentPushToggle() {
    if (residentPushCanDisable) {
      handleResidentPushDisable();
    } else {
      handleResidentPushEnable();
    }
  }

  // Disable push notifications
  async function handlePushDisable() {
    setPushBusy(true);
    setPushMessage("");
    try {
      try {
        localStorage.setItem("evacway_push_enabled", "false");
      } catch {
        // ignore storage errors
      }
      if (subscription) {
        try {
          const result = await api.removePushSubscription(subscription.endpoint);
          if (result.should_unsubscribe) await subscription.unsubscribe();
        } catch {
          // ignore backend removal error if already removed
        }
      }
      setSubscription(null);
      setPushState("inactive");
      setPushMessage("Push notifications disabled on this device.");
      window.dispatchEvent(
        new CustomEvent("evacway:push-status-changed", {
          detail: { status: "inactive", subscription: null },
        })
      );
    } catch (error) {
      setPushMessage(error.message || "Could not disable push notifications.");
    } finally {
      setPushBusy(false);
    }
  }

  function dismissPushPrompt() {
    setPushDismissed(true);
    try {
      sessionStorage.setItem(PUSH_DISMISSED_KEY, "true");
    } catch { }
  }

  function handleToggleAlertSound() {
    unlockAlertAudio();
    setSoundMuted((prev) => {
      const nextMuted = !prev;
      setAlertSoundMuted(nextMuted);
      return nextMuted;
    });
  }

  function handleTestAlertSound() {
    unlockAlertAudio();
    playAlertSound("rescue", { force: true });
  }

  // Close notification panel on click outside or Escape
  useEffect(() => {
    if (!open) return;
    function handleClickOutside(event) {
      if (bellRef.current && bellRef.current.contains(event.target)) return;
      const panelEl = document.querySelector(".notification-panel");
      if (panelEl && panelEl.contains(event.target)) return;
      const backdropEl = document.querySelector(".notification-mobile-backdrop");
      if (backdropEl && backdropEl.contains(event.target)) return;
      setOpen(false);
    }
    function handleKeyDown(event) {
      if (event.key === "Escape") {
        setOpen(false);
        bellRef.current?.focus();
      }
    }
    document.addEventListener("mousedown", handleClickOutside);
    document.addEventListener("touchstart", handleClickOutside);
    window.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("mousedown", handleClickOutside);
      document.removeEventListener("touchstart", handleClickOutside);
      window.removeEventListener("keydown", handleKeyDown);
    };
  }, [open]);

  useEffect(() => {
    if (!open) return undefined;

    function positionPanel() {
      const rect = bellRef.current?.getBoundingClientRect();
      if (!rect) return;

      const panelWidth = Math.min(390, window.innerWidth - 24);
      const top = Math.min(rect.bottom + 8, window.innerHeight - 180);
      const maxHeight = Math.max(180, window.innerHeight - top - 16);

      let left;
      if (window.innerWidth <= 1024 || rect.left > window.innerWidth / 2) {
        left = rect.right - panelWidth;
      } else {
        left = rect.left;
      }

      if (left < 12) left = 12;
      if (left + panelWidth > window.innerWidth - 12) {
        left = window.innerWidth - panelWidth - 12;
      }

      setPanelPosition({ left, top, width: panelWidth, maxHeight });
    }

    positionPanel();
    window.addEventListener("resize", positionPanel);
    window.addEventListener("scroll", positionPanel, true);
    return () => {
      window.removeEventListener("resize", positionPanel);
      window.removeEventListener("scroll", positionPanel, true);
    };
  }, [open]);

  function removeNotificationFromCache(notification) {
    queryClient.setQueryData(queryKeys.notifications, (current) => {
      if (!current) return current;
      const nextList = (current.notifications || []).filter(
        (item) =>
          item.id !== notification.id &&
          (isResidentAudience || !(
            notification.resource_type &&
            notification.resource_id != null &&
            item.resource_type === notification.resource_type &&
            item.resource_id === notification.resource_id
          ))
      );
      return {
        ...current,
        notifications: nextList,
        unread_count: nextList.length,
      };
    });
  }

  async function handleSelect(notification) {
    removeNotificationFromCache(notification);
    setOpen(false);
    if (isResidentAudience) window.focus();
    if (typeof onSelect === "function") {
      onSelect(notification);
    }
    try {
      await api.markNotificationRead(notification.id);
      await queryClient.invalidateQueries({ queryKey: queryKeys.notifications });
    } catch {
      // Navigation should still work if removing fails temporarily.
    }
  }

  async function handleDismissOne(event, notification) {
    event.stopPropagation();
    removeNotificationFromCache(notification);
    try {
      await api.markNotificationRead(notification.id);
      await queryClient.invalidateQueries({ queryKey: queryKeys.notifications });
    } catch {
      // Ignore temporary errors
    }
  }

  async function handleClearAll() {
    queryClient.setQueryData(queryKeys.notifications, (current) =>
      current ? { ...current, notifications: [], unread_count: 0 } : current
    );
    try {
      await api.clearAllNotifications();
      await queryClient.invalidateQueries({ queryKey: queryKeys.notifications });
    } catch {
      // Ignore temporary errors
    }
  }

  function renderNotificationIcon(notification) {
    if (notification.resource_type === "evacuation_operation") {
      return <FontAwesomeIcon icon={faBell} />;
    }
    if (notification.is_emergency) {
      return <FontAwesomeIcon icon={faTriangleExclamation} />;
    }
    if (notification.resource_type === "resident_registration" || notification.resource_type === "resident_account") {
      return <FontAwesomeIcon icon={faUserPlus} />;
    }
    if (notification.resource_type === "rescue_request") {
      return <FontAwesomeIcon icon={faLifeRing} />;
    }
    if (notification.resource_type === "hazard_report") {
      return <FontAwesomeIcon icon={faTriangleExclamation} />;
    }
    if (notification.resource_type === "resident_feedback") {
      return <FontAwesomeIcon icon={faCommentDots} />;
    }
    return <FontAwesomeIcon icon={faCheck} />;
  }

  const isPushActive = pushState === "active";
  const showPushPrompt = !isResidentAudience && ((!isPushActive && !pushDismissed && pushState !== "unsupported") || justActivated);
  const residentPushNeedsAttention =
    isResidentAudience &&
    residentPushSupported &&
    (
      pushState === "inactive" ||
      pushState === "denied" ||
      (
        pushState === "checking" &&
        residentCheckDelayed &&
        Notification.permission !== "granted"
      )
    );
  const showPushWarning = isResidentAudience
    ? residentPushNeedsAttention
    : !isPushActive;
  const showResidentPushReminder =
    residentPushNeedsAttention && !residentReminderDismissed && !open;

  useEffect(() => {
    if (!isResidentAudience || pushState !== "checking") {
      setResidentCheckDelayed(false);
      return undefined;
    }

    const timeoutId = window.setTimeout(() => setResidentCheckDelayed(true), 800);
    return () => window.clearTimeout(timeoutId);
  }, [isResidentAudience, pushState]);

  useEffect(() => {
    const dialog = residentReminderDialogRef.current;
    if (!dialog) return undefined;

    if (showResidentPushReminder && !dialog.open) {
      dialog.showModal();
    } else if (!showResidentPushReminder && dialog.open) {
      dialog.close();
    }

    return () => {
      if (dialog.open) dialog.close();
    };
  }, [showResidentPushReminder]);

  return (
    <>
      <div className="notification-center">
        <button
          ref={bellRef}
          type="button"
          className={`notification-bell ${showPushWarning ? "has-push-warning" : ""}`}
          aria-label={`${isResidentAudience ? "Evacuation alerts" : "Notifications"}${unreadCount ? `, ${unreadCount} unread` : ""}${residentPushNeedsAttention ? ", push alerts are off or blocked; open to enable" : ""}`}
          aria-expanded={open}
          onClick={() => setOpen((value) => !value)}
          title={isResidentAudience
            ? residentPushNeedsAttention
              ? pushState === "checking"
                ? "Checking evacuation alert status"
                : pushState === "denied"
                  ? "Notifications are blocked. Open to view evacuation alert settings."
                  : "Evacuation alerts are off. Open to enable."
              : "Evacuation alerts"
            : (!isPushActive ? "Notifications (Push alerts inactive on this device)" : "Notifications")}
        >
          <FontAwesomeIcon icon={faBell} />
          {unreadCount > 0 && <span className="notification-count">{unreadCount > 99 ? "99+" : unreadCount}</span>}
          {showPushWarning && (isResidentAudience || unreadCount === 0) && (
            <span
              className={`notification-dot-inactive ${isResidentAudience ? "is-resident-warning" : ""}`}
              title={isResidentAudience ? "Evacuation alerts need attention" : "Push notifications inactive"}
            />
          )}
        </button>
      </div>

      {isResidentAudience && createPortal(
        <dialog
          ref={residentReminderDialogRef}
          className="notification-resident-push-dialog"
          aria-labelledby="resident-push-reminder-title"
          aria-describedby="resident-push-reminder-description"
          onCancel={(event) => {
            event.preventDefault();
            setResidentReminderDismissed(true);
          }}
        >
          <div className="notification-resident-push-dialog-head">
            <div className="notification-push-banner-title">
              <FontAwesomeIcon
                icon={pushState === "checking" ? faSpinner : faBell}
                className="text-blue-600"
                spin={pushState === "checking"}
              />
              <strong id="resident-push-reminder-title">
                {pushState === "checking"
                  ? "Checking evacuation alerts"
                  : pushState === "denied"
                    ? "Browser notifications are blocked"
                    : "Evacuation alerts are off"}
              </strong>
            </div>
            <button
              type="button"
              className="notification-push-close-btn"
              aria-label="Dismiss evacuation alerts reminder"
              autoFocus={pushState !== "inactive"}
              onClick={() => setResidentReminderDismissed(true)}
            >
              <FontAwesomeIcon icon={faXmark} />
            </button>
          </div>
          <p id="resident-push-reminder-description">
            {pushState === "checking"
              ? "Checking whether this device is set up to receive evacuation alerts."
              : pushState === "denied"
                ? "Allow notifications in your browser settings, then return to EvacWay."
                : "Turn them on to get urgent updates when an evacuation opens, is extended, or closes."}
          </p>
          {pushMessage && <p className="notification-push-status" role="status">{pushMessage}</p>}
          {pushState === "inactive" && (
            <div className="notification-push-banner-actions">
              <button
                type="button"
                className="notification-push-allow-btn"
                autoFocus
                onClick={handleResidentPushEnable}
                disabled={pushBusy}
              >
                <FontAwesomeIcon icon={pushBusy ? faSpinner : faBell} spin={pushBusy} />
                {pushBusy ? "Activating..." : "Enable evacuation alerts"}
              </button>
            </div>
          )}
        </dialog>,
        document.body
      )}

      {open && isResidentAudience && createPortal(
        <div
          className="notification-mobile-backdrop"
          aria-hidden="true"
          onClick={() => setOpen(false)}
        />,
        document.body
      )}

      {open && panelPosition && createPortal(
        <section className="notification-panel" style={panelPosition} aria-label={isResidentAudience ? "Evacuation alerts" : "Notifications"}>
          <header className="notification-panel-head">
            <div className="notification-head-left">
              <h2>{isResidentAudience ? "Evacuation alerts" : "Notifications"}</h2>
              <span className="notification-unread-pill">{unreadCount} unread</span>
            </div>
            <div className="notification-head-right">
              {notifications.length > 0 && (
                <button
                  type="button"
                  className="notification-clear-all-btn"
                  onClick={handleClearAll}
                  title="Remove all notifications"
                >
                  Clear all
                </button>
              )}
              {!isResidentAudience && isPushActive && (
                <span className="notification-push-badge is-active" title="Push notifications active on this browser">
                  <FontAwesomeIcon icon={faCircleCheck} /> Push Active
                </span>
              )}
            </div>
          </header>

          {isResidentAudience && residentPushSupported && (
            <div className="notification-evacuation-push">
              <div className="notification-evacuation-push-copy">
                <span>Get urgent alerts when an evacuation opens, is extended, or closes.</span>
                <small role="status">
                  {pushState === "active"
                    ? "On"
                    : pushState === "denied"
                      ? "Blocked in browser settings"
                      : "Off"}
                </small>
              </div>
              {pushMessage && <span className="notification-push-status" role="status">{pushMessage}</span>}
              <button
                type="button"
                aria-label={
                  residentPushCanDisable
                    ? "Disable evacuation alerts"
                    : "Enable evacuation alerts"
                }
                className={`notification-push-toggle ${pushState === "active" ? "" : "is-enable"}`}
                onClick={handleResidentPushToggle}
                disabled={pushBusy || pushState === "checking"}
              >
                <FontAwesomeIcon icon={pushState === "active" ? faBellSlash : faBell} />
                {pushBusy
                  ? pushState === "active" ? "Updating..." : "Activating..."
                  : residentPushCanDisable
                    ? "Disable evacuation alerts"
                    : "Enable evacuation alerts"}
              </button>
            </div>
          )}

          {/* Staff push activation prompt */}
          {showPushPrompt && (
            <div className={`notification-push-banner ${justActivated ? "is-success" : ""}`}>
              {justActivated ? (
                <div className="notification-push-success-msg">
                  <FontAwesomeIcon icon={faCircleCheck} className="text-emerald-500" />
                  <span>Push notifications activated! You'll receive real-time alerts.</span>
                </div>
              ) : (
                <>
                  <div className="notification-push-banner-body">
                    <div className="notification-push-banner-title">
                      <FontAwesomeIcon icon={faBell} className="text-blue-600" />
                      <strong>Activate Push Notifications</strong>
                    </div>
                    <p>
                      Receive instant alerts when resident registrations or emergency rescues arrive.
                    </p>
                  </div>
                  <div className="notification-push-banner-actions">
                    <button
                      type="button"
                      className="notification-push-allow-btn"
                      onClick={handlePushEnable}
                      disabled={pushBusy}
                    >
                      {pushBusy ? (
                        <>
                          <FontAwesomeIcon icon={faSpinner} spin /> Activating...
                        </>
                      ) : (
                        "Allow & Activate"
                      )}
                    </button>
                    <button
                      type="button"
                      className="notification-push-close-btn"
                      onClick={dismissPushPrompt}
                      title="Dismiss for this session"
                    >
                      <FontAwesomeIcon icon={faXmark} />
                    </button>
                  </div>
                </>
              )}
            </div>
          )}

          <div className="notification-list">
            {isResidentAudience && notificationsQuery.isLoading ? (
              <p className="notification-empty">Loading evacuation alerts...</p>
            ) : isResidentAudience && notificationsQuery.isError ? (
              <div className="notification-empty" role="status">
                <span>Could not load evacuation alerts.</span>
                <button
                  type="button"
                  className="notification-push-toggle is-enable"
                  onClick={() => refetchNotifications()}
                >
                  Try again
                </button>
              </div>
            ) : notifications.length === 0 ? (
              <p className="notification-empty">
                {isResidentAudience ? "No evacuation alerts yet." : "No notifications yet."}
              </p>
            ) : notifications.map((notification) => {
              const isResident = notification.resource_type === "resident_registration" || notification.resource_type === "resident_account";
              return (
                <div
                  key={notification.id}
                  className={`notification-item ${notification.is_read ? "is-read" : "is-unread"} ${notification.is_emergency ? "is-emergency" : isResident ? "is-resident" : ""
                    }`}
                  role="button"
                  tabIndex={0}
                  onClick={() => handleSelect(notification)}
                  onKeyDown={(e) => {
                    if (e.key === "Enter" || e.key === " ") {
                      e.preventDefault();
                      handleSelect(notification);
                    }
                  }}
                >
                  <span className="notification-item-icon">
                    {renderNotificationIcon(notification)}
                  </span>
                  <span className="notification-item-copy">
                    <strong>{notification.title}</strong>
                    <span>{notification.message}</span>
                    <small>{notification.created_at ? formatManilaDateTime(notification.created_at) : ""}</small>
                  </span>
                  <button
                    type="button"
                    className="notification-item-dismiss"
                    onClick={(e) => handleDismissOne(e, notification)}
                    aria-label="Remove notification"
                    title="Remove notification"
                  >
                    <FontAwesomeIcon icon={faXmark} />
                  </button>
                </div>
              );
            })}
          </div>

          {!isResidentAudience && <footer className="notification-panel-footer">
            <div className="notification-sound-row">
              <button
                type="button"
                onClick={handleToggleAlertSound}
                className={`notification-sound-toggle ${soundMuted ? "is-muted" : ""}`}
                title={soundMuted ? "Unmute hazard & rescue alert sounds" : "Mute hazard & rescue alert sounds"}
              >
                <FontAwesomeIcon icon={soundMuted ? faVolumeXmark : faVolumeHigh} />
                {soundMuted ? "Alert sound: Muted" : "Alert sound: On"}
              </button>
              <button
                type="button"
                onClick={handleTestAlertSound}
                className="notification-sound-test-btn is-rescue"
                title="Preview hazard & rescue alert sound"
              >
                Test alert sound
              </button>
            </div>
            {isPushActive ? (
              <button type="button" onClick={handlePushDisable} disabled={pushBusy} className="notification-push-toggle">
                <FontAwesomeIcon icon={faBellSlash} />
                {pushBusy ? "Updating..." : "Disable push notifications"}
              </button>
            ) : pushState !== "unsupported" ? (
              <button type="button" onClick={handlePushEnable} disabled={pushBusy} className="notification-push-toggle is-enable">
                <FontAwesomeIcon icon={faBell} />
                {pushBusy ? "Activating..." : "Enable push notifications"}
              </button>
            ) : null}
            {pushMessage && !justActivated && <span className="notification-push-status" role="status">{pushMessage}</span>}
          </footer>}
        </section>,
        document.body
      )}
    </>
  );
}
