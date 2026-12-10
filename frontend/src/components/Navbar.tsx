import React from "react";
import { Plus } from "lucide-react";
import type { SyncStatus, ThemeMode } from "../types";
import { BrandLogo } from "./BrandLogo";
import { SettingsMenu } from "./SettingsMenu";

interface NavbarProps {
  email?: string | null;
  busy: boolean;
  switchingAccount: boolean;
  hasMessages: boolean;
  themeMode: ThemeMode;
  syncStatus: SyncStatus | null;
  syncing: boolean;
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
  syncStatus,
  syncing,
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
        disabled={busy}
        aria-label="BridgeAI by BridgeLabz home - start new chat"
      >
        <span className="brand-mark">
          <BrandLogo size={22} />
        </span>
        <span className="brand-text">
          <strong>BridgeAI</strong>
          <span>by BridgeLabz</span>
        </span>
      </button>

      <div className="topbar-right">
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
          onChangeTheme={onChangeTheme}
          email={email}
          busy={busy}
          switchingAccount={switchingAccount}
          syncStatus={syncStatus}
          syncing={syncing}
          onSyncNow={onSyncNow}
          onClearMemory={onClearMemory}
          onSwitchAccount={onSwitchAccount}
          placement="bottom"
        />
      </div>
    </header>
  );
};
