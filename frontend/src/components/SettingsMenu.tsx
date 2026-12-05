import React, { useEffect, useRef, useState } from "react";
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
} from "lucide-react";
import type { SyncStatus, ThemeMode } from "../types";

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
  placement?: "top" | "bottom";
}

const THEME_OPTIONS: Array<{ value: ThemeMode; label: string; icon: "system" | "light" | "dark" }> = [
  { value: "system", label: "System", icon: "system" },
  { value: "light", label: "Light", icon: "light" },
  { value: "dark", label: "Dark", icon: "dark" },
];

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
  placement = "bottom",
}) => {
  const [open, setOpen] = useState(false);
  const [clearingMemory, setClearingMemory] = useState(false);
  const [memoryCleared, setMemoryCleared] = useState(false);
  const containerRef = useRef<HTMLDivElement>(null);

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
