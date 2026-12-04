import React from "react";
import { Mail, Plus, RefreshCw, SlidersHorizontal } from "lucide-react";
import type { SyncStatus, ThemeMode } from "../types";
import { SettingsMenu } from "./SettingsMenu";

interface NavbarProps {
  email?: string | null;
  busy: boolean;
  switchingAccount: boolean;
  hasMessages: boolean;
  themeMode: ThemeMode;
  resolvedTheme: "light" | "dark";
  syncStatus: SyncStatus | null;
  syncing: boolean;
  preferencesOpen: boolean;
  onTogglePreferences: () => void;
  onChangeTheme: (mode: ThemeMode) => void;
  onSyncNow: () => void;
  onClearMemory: () => Promise<boolean>;
  onSwitchAccount: () => void;
  onResetChat: () => void;
}

export const Navbar: React.FC<NavbarProps> = ({
  email,
  busy,
  switchingAccount,
  hasMessages,
  themeMode,
  resolvedTheme,
  syncStatus,
  syncing,
  preferencesOpen,
  onTogglePreferences,
  onChangeTheme,
  onSyncNow,
  onClearMemory,
  onSwitchAccount,
  onResetChat,
}) => {
  return (
    <header className="topbar app-topbar">
      <button
        className="brand"
        type="button"
        onClick={onResetChat}
        aria-label="BridgeAI Email Agent home - start new chat"
      >
        <span className="brand-mark">
          <Mail size={16} strokeWidth={2.2} />
        </span>
        <span className="brand-text">
          <strong>BridgeAI</strong>
          <span>Email Agent</span>
        </span>
      </button>

      <div className="topbar-right">
        {email && (
          <button
            type="button"
            className="connected-account"
            onClick={onSyncNow}
            disabled={syncing}
            title={
              syncStatus
                ? `Connected to ${email} · ${syncStatus.indexed_count} emails indexed (click to sync)`
                : `Connected to ${email} (click to sync)`
            }
          >
            <span className={`status-dot ${syncing ? "is-syncing" : ""}`} aria-hidden="true" />
            <span className="connected-email-text">{email}</span>
            {syncing ? (
              <RefreshCw size={11} className="spin sync-chip-icon" aria-hidden="true" />
            ) : syncStatus && syncStatus.indexed_count > 0 ? (
              <span className="sync-count-badge tabular-nums">{syncStatus.indexed_count}</span>
            ) : null}
          </button>
        )}

        <button
          className="nav-action-button new-chat-button"
          type="button"
          onClick={onResetChat}
          disabled={busy || !hasMessages}
          title="Start a fresh chat"
          aria-label="New chat"
        >
          <Plus size={15} />
          <span className="nav-label">New chat</span>
        </button>

        <button
          className={`nav-action-button rules-toggle-button ${preferencesOpen ? "is-open" : ""}`}
          type="button"
          onClick={onTogglePreferences}
          aria-label="Importance rubric and rules"
          aria-expanded={preferencesOpen}
          title="Importance Rubric & Rules"
        >
          <SlidersHorizontal size={14} />
          <span className="nav-label">Rules</span>
        </button>

        <SettingsMenu
          themeMode={themeMode}
          resolvedTheme={resolvedTheme}
          onChangeTheme={onChangeTheme}
          email={email}
          busy={busy}
          switchingAccount={switchingAccount}
          syncStatus={syncStatus}
          syncing={syncing}
          onSyncNow={onSyncNow}
          onClearMemory={onClearMemory}
          onSwitchAccount={onSwitchAccount}
          onOpenPreferences={onTogglePreferences}
          placement="bottom"
        />
      </div>
    </header>
  );
};
