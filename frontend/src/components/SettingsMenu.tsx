import React, { useCallback, useEffect, useRef, useState } from "react";
import {
  Check,
  Eraser,
  LoaderCircle,
  LogOut,
  Monitor,
  Moon,
  RefreshCw,
  Settings,
  Sun,
  X,
} from "lucide-react";
import type { SyncStatus, ThemeMode, UserPreferenceRule, UserPreferences } from "../types";

interface SettingsMenuProps {
  themeMode: ThemeMode;
  resolvedTheme: "light" | "dark";
  onChangeTheme: (mode: ThemeMode) => void;
  email?: string | null;
  busy?: boolean;
  switchingAccount?: boolean;
  syncStatus?: SyncStatus | null;
  syncing?: boolean;
  onSyncNow?: () => void;
  onClearMemory?: () => Promise<boolean>;
  onSwitchAccount?: () => void;
  onOpenPreferences?: () => void;
  placement?: "top" | "bottom";
}

const THEME_OPTIONS: Array<{ value: ThemeMode; label: string; icon: "system" | "light" | "dark" }> = [
  { value: "system", label: "System", icon: "system" },
  { value: "light", label: "Light", icon: "light" },
  { value: "dark", label: "Dark", icon: "dark" },
];

function formatRuleLabel(rule: UserPreferenceRule): string {
  if (rule.rule_type === "exclude_sender") return `Skip sender: ${rule.target_pattern}`;
  if (rule.rule_type === "exclude_keyword") return `Skip topic: ${rule.target_pattern}`;
  if (rule.rule_type === "priority_override") {
    return `${rule.target_pattern} → ${rule.priority_level || "Low"}`;
  }
  return rule.target_pattern;
}

export const SettingsMenu: React.FC<SettingsMenuProps> = ({
  themeMode,
  resolvedTheme,
  onChangeTheme,
  email,
  busy = false,
  switchingAccount = false,
  syncStatus,
  syncing = false,
  onSyncNow,
  onClearMemory,
  onSwitchAccount,
  onOpenPreferences,
  placement = "bottom",
}) => {
  const [open, setOpen] = useState(false);
  const [clearingMemory, setClearingMemory] = useState(false);
  const [memoryCleared, setMemoryCleared] = useState(false);
  const [preferences, setPreferences] = useState<UserPreferences | null>(null);
  const [loadingPrefs, setLoadingPrefs] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

  const loadPreferences = useCallback(async () => {
    if (!email) return;
    setLoadingPrefs(true);
    try {
      const response = await fetch("/agent/preferences", { cache: "no-store" });
      if (response.ok) {
        const data = (await response.json()) as UserPreferences;
        setPreferences(data);
      }
    } catch {
      // Non-critical preferences fetch
    } finally {
      setLoadingPrefs(false);
    }
  }, [email]);

  useEffect(() => {
    if (open && email) {
      void loadPreferences();
    }
  }, [open, email, loadPreferences]);

  useEffect(() => {
    if (!open) return;

    function handlePointerDown(event: PointerEvent) {
      if (containerRef.current && !containerRef.current.contains(event.target as Node)) {
        setOpen(false);
      }
    }

    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        setOpen(false);
      }
    }

    document.addEventListener("pointerdown", handlePointerDown);
    document.addEventListener("keydown", handleKeyDown);
    return () => {
      document.removeEventListener("pointerdown", handlePointerDown);
      document.removeEventListener("keydown", handleKeyDown);
    };
  }, [open]);

  async function handleClearMemoryClick() {
    if (!onClearMemory || clearingMemory) return;
    setClearingMemory(true);
    const ok = await onClearMemory();
    setClearingMemory(false);
    if (ok) {
      setMemoryCleared(true);
      window.setTimeout(() => setMemoryCleared(false), 2200);
    }
  }

  async function handleDeleteRule(rule?: UserPreferenceRule) {
    try {
      const params = new URLSearchParams();
      if (rule) {
        params.set("rule_type", rule.rule_type);
        params.set("target_pattern", rule.target_pattern);
      }
      const query = params.toString();
      const response = await fetch(`/agent/preferences/rules${query ? `?${query}` : ""}`, {
        method: "DELETE",
      });
      if (response.ok) {
        const data = (await response.json()) as UserPreferences;
        setPreferences(data);
      }
    } catch {
      // Ignore transient errors
    }
  }

  const rules = preferences?.rules || [];
  const profile = preferences?.profile;
  const learnedCount = preferences?.learned_senders?.length || 0;
  const hasPersonalization = Boolean(
    rules.length > 0 ||
      profile?.preferred_style ||
      profile?.focus_topics ||
      profile?.vip_senders ||
      profile?.importance_rubric ||
      learnedCount > 0
  );

  return (
    <div className="settings-menu-wrap" ref={containerRef}>
      <button
        type="button"
        className={`nav-icon-button ${open ? "is-open" : ""}`}
        onClick={() => setOpen((prev) => !prev)}
        aria-label="Open settings"
        aria-expanded={open}
        aria-haspopup="dialog"
        title="Settings"
      >
        <Settings size={16} />
      </button>

      {open && (
        <div
          className={`settings-popover ${placement === "top" ? "place-top" : "place-bottom"}`}
          role="dialog"
          aria-label="Settings"
        >
          <div className="settings-section">
            <div className="settings-section-header">
              <span>Appearance</span>
              <span className="settings-hint">
                {themeMode === "system"
                  ? `Auto (${resolvedTheme === "dark" ? "Dark" : "Light"})`
                  : themeMode === "dark"
                  ? "Dark"
                  : "Light"}
              </span>
            </div>

            <div className="theme-segmented" role="radiogroup" aria-label="Theme">
              {THEME_OPTIONS.map((option) => {
                const active = themeMode === option.value;
                return (
                  <button
                    key={option.value}
                    type="button"
                    role="radio"
                    aria-checked={active}
                    className={`theme-option ${active ? "is-active" : ""}`}
                    onClick={() => onChangeTheme(option.value)}
                  >
                    {option.icon === "system" && <Monitor size={14} />}
                    {option.icon === "light" && <Sun size={14} />}
                    {option.icon === "dark" && <Moon size={14} />}
                    <span>{option.label}</span>
                  </button>
                );
              })}
            </div>
          </div>

          {email && (
            <div className="settings-section settings-divider">
              <div className="settings-section-header">
                <span>Importance &amp; Rules</span>
                {hasPersonalization && (
                  <button
                    type="button"
                    className="settings-clear-link"
                    onClick={() => void handleDeleteRule()}
                    disabled={busy}
                  >
                    Reset all
                  </button>
                )}
              </div>

              {loadingPrefs && !preferences ? (
                <div className="preference-empty-note">Loading…</div>
              ) : hasPersonalization ? (
                <div className="preference-list">
                  {profile?.vip_senders && (
                    <div className="preference-profile-note">
                      <strong>VIPs:</strong> {profile.vip_senders}
                    </div>
                  )}
                  {profile?.focus_topics && (
                    <div className="preference-profile-note">
                      <strong>Focus:</strong> {profile.focus_topics}
                    </div>
                  )}
                  {profile?.preferred_style && (
                    <div className="preference-profile-note">
                      <strong>Style:</strong> {profile.preferred_style}
                    </div>
                  )}
                  {learnedCount > 0 && (
                    <div className="preference-profile-note">
                      <strong>Learned contacts:</strong> {learnedCount} from chat &amp; replies
                    </div>
                  )}
                  {rules.length > 0 && (
                    <div className="preference-chips">
                      {rules.map((rule) => (
                        <span
                          key={`${rule.rule_type}:${rule.target_pattern}`}
                          className="preference-chip"
                          title={formatRuleLabel(rule)}
                        >
                          <span className="preference-chip-text">{formatRuleLabel(rule)}</span>
                          <button
                            type="button"
                            className="preference-chip-remove"
                            onClick={() => void handleDeleteRule(rule)}
                            aria-label={`Remove rule ${rule.target_pattern}`}
                            title="Remove rule"
                          >
                            <X size={11} />
                          </button>
                        </span>
                      ))}
                    </div>
                  )}
                </div>
              ) : (
                <div className="preference-empty-note">
                  Using global importance rubric. Customize VIPs, topics, or exclusions anytime.
                </div>
              )}

              {onOpenPreferences && (
                <button
                  type="button"
                  className="settings-action-button"
                  onClick={() => {
                    setOpen(false);
                    onOpenPreferences();
                  }}
                >
                  <span>Edit importance &amp; rules</span>
                </button>
              )}
            </div>
          )}

          {onSyncNow && (
            <div className="settings-section settings-divider">
              <div className="settings-section-header">
                <span>Inbox Index</span>
                <span className="settings-hint tabular-nums">
                  {syncStatus ? `${syncStatus.indexed_count} indexed` : "Local summary"}
                </span>
              </div>
              <button
                type="button"
                className="settings-action-button"
                disabled={busy || syncing}
                onClick={onSyncNow}
              >
                {syncing ? <LoaderCircle size={14} className="spin" /> : <RefreshCw size={14} />}
                <span>{syncing ? "Syncing inbox…" : "Sync inbox now"}</span>
              </button>
              {onClearMemory && (
                <button
                  type="button"
                  className="settings-action-button"
                  disabled={busy || clearingMemory}
                  onClick={() => void handleClearMemoryClick()}
                >
                  {clearingMemory ? (
                    <LoaderCircle size={14} className="spin" />
                  ) : memoryCleared ? (
                    <Check size={14} className="text-success" />
                  ) : (
                    <Eraser size={14} />
                  )}
                  <span>
                    {clearingMemory
                      ? "Clearing memory…"
                      : memoryCleared
                      ? "AI memory cleared"
                      : "Clear AI memory"}
                  </span>
                </button>
              )}
            </div>
          )}

          {onSwitchAccount && (
            <div className="settings-section settings-divider">
              <div className="settings-section-header">
                <span>Gmail Account</span>
                <span className="settings-hint">Read-only</span>
              </div>
              {email && (
                <div className="settings-account-pill" title={email}>
                  <span className="status-dot" aria-hidden="true" />
                  <span className="settings-account-email">{email}</span>
                </div>
              )}
              <button
                type="button"
                className="settings-action-button switch-account-button"
                disabled={busy || switchingAccount}
                onClick={() => {
                  setOpen(false);
                  onSwitchAccount();
                }}
              >
                {switchingAccount ? (
                  <LoaderCircle size={14} className="spin" />
                ) : (
                  <LogOut size={14} />
                )}
                <span>{switchingAccount ? "Switching account…" : "Switch Google account"}</span>
              </button>
            </div>
          )}
        </div>
      )}
    </div>
  );
};
