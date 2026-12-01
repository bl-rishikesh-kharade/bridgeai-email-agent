import React from "react";
import { LoaderCircle, LogOut, Mail, Plus } from "lucide-react";

interface NavbarProps {
  email?: string | null;
  busy: boolean;
  switchingAccount: boolean;
  hasMessages: boolean;
  onSwitchAccount: () => void;
  onResetChat: () => void;
}

export const Navbar: React.FC<NavbarProps> = ({
  email,
  busy,
  switchingAccount,
  hasMessages,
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
        <button
          className="nav-action-button switch-account-button"
          type="button"
          onClick={onSwitchAccount}
          disabled={busy || switchingAccount}
          title={email ? `Switch Google account (${email})` : "Switch Google account"}
          aria-label="Switch Google account"
        >
          {switchingAccount ? (
            <LoaderCircle size={15} className="spin" />
          ) : (
            <LogOut size={15} />
          )}
          <span className="nav-label-full">
            {switchingAccount ? "Switching…" : "Switch account"}
          </span>
          <span className="nav-label-compact">
            {switchingAccount ? "…" : "Switch"}
          </span>
        </button>
      </div>
    </header>
  );
};
