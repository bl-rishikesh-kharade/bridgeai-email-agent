import React from "react";
import { Mail, Plus } from "lucide-react";
import type { ThemeMode } from "../types";
import { SettingsMenu } from "./SettingsMenu";

interface NavbarProps {
  email?: string | null;
  busy: boolean;
  switchingAccount: boolean;
  hasMessages: boolean;
  themeMode: ThemeMode;
  resolvedTheme: "light" | "dark";
  onChangeTheme: (mode: ThemeMode) => void;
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
  onChangeTheme,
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
          <Mail size={18} />
        </span>
        <span className="brand-text">
          <strong>BridgeAI</strong>
          <span>Email Agent</span>
        </span>
      </button>

      <div className="topbar-right">
        {email && (
          <span className="connected-account" title={`Connected to ${email}`}>
            <span className="status-dot" aria-hidden="true" />
            <span className="connected-email-text">{email}</span>
          </span>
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

        <SettingsMenu
          themeMode={themeMode}
          resolvedTheme={resolvedTheme}
          onChangeTheme={onChangeTheme}
          email={email}
          busy={busy}
          switchingAccount={switchingAccount}
          onSwitchAccount={onSwitchAccount}
          placement="bottom"
        />
      </div>
    </header>
  );
};
