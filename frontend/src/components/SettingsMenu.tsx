import React, { useEffect, useRef, useState } from "react";
import { LoaderCircle, LogOut, Monitor, Moon, Settings, Sun } from "lucide-react";
import type { ThemeMode } from "../types";

interface SettingsMenuProps {
  themeMode: ThemeMode;
  resolvedTheme: "light" | "dark";
  onChangeTheme: (mode: ThemeMode) => void;
  email?: string | null;
  busy?: boolean;
  switchingAccount?: boolean;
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
  onSwitchAccount,
  placement = "bottom",
}) => {
  const [open, setOpen] = useState(false);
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

          {onSwitchAccount && (
            <div className="settings-section settings-divider">
              <div className="settings-section-header">
                <span>Gmail Account</span>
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
