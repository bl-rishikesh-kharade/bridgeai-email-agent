import React, { useEffect, useRef, useState } from "react";
import { MessageSquare, PanelLeft, Search, SquarePen, Trash2, X } from "lucide-react";
import type { ChatThread, ThemeMode } from "../types";
import { SettingsMenu } from "./SettingsMenu";

interface SidebarProps {
  open: boolean;
  mobileOpen: boolean;
  email?: string | null;
  busy: boolean;
  switchingAccount: boolean;
  threads: ChatThread[];
  activeThreadId: string | null;
  themeMode: ThemeMode;
  resolvedTheme: "light" | "dark";
  onToggleDesktop: () => void;
  onCloseMobile: () => void;
  onNewChat: () => void;
  onSelectThread: (threadId: string) => void;
  onDeleteThread: (threadId: string) => void;
  onChangeTheme: (mode: ThemeMode) => void;
  onSwitchAccount: () => void;
}

export const Sidebar: React.FC<SidebarProps> = ({
  open,
  mobileOpen,
  email,
  busy,
  switchingAccount,
  threads,
  activeThreadId,
  themeMode,
  resolvedTheme,
  onToggleDesktop,
  onCloseMobile,
  onNewChat,
  onSelectThread,
  onDeleteThread,
  onChangeTheme,
  onSwitchAccount,
}) => {
  const [searchOpen, setSearchOpen] = useState(false);
  const [searchQuery, setSearchQuery] = useState("");
  const searchInputRef = useRef<HTMLInputElement>(null);

  useEffect(() => {
    if (searchOpen) {
      searchInputRef.current?.focus();
    }
  }, [searchOpen]);

  const normalizedQuery = searchQuery.trim().toLowerCase();
  const visibleThreads = normalizedQuery
    ? threads.filter(
        (thread) =>
          thread.title.toLowerCase().includes(normalizedQuery) ||
          thread.messages.some((m) => m.text.toLowerCase().includes(normalizedQuery))
      )
    : threads;

  return (
    <>
      {mobileOpen && (
        <div
          className="sidebar-backdrop"
          onClick={onCloseMobile}
          aria-hidden="true"
        />
      )}

      <aside
        className={`sidebar ${open ? "is-open" : "is-collapsed"} ${
          mobileOpen ? "is-mobile-open" : ""
        }`}
        aria-label="Chat navigation"
      >
        <div className="sidebar-header">
          <button
            type="button"
            className="sidebar-brand"
            onClick={() => {
              onNewChat();
              onCloseMobile();
            }}
            title="Start a new chat"
          >
            BridgeAI
          </button>

          <button
            type="button"
            className="sidebar-icon-btn desktop-toggle-btn"
            onClick={onToggleDesktop}
            title="Close sidebar"
            aria-label="Close sidebar"
          >
            <PanelLeft size={17} />
          </button>

          <button
            type="button"
            className="sidebar-icon-btn mobile-close-btn"
            onClick={onCloseMobile}
            title="Close sidebar"
            aria-label="Close sidebar"
          >
            <X size={17} />
          </button>
        </div>

        <nav className="sidebar-actions" aria-label="Primary actions">
          <button
            type="button"
            className="sidebar-action-item"
            disabled={busy}
            onClick={() => {
              onNewChat();
              onCloseMobile();
            }}
          >
            <SquarePen size={16} />
            <span>New chat</span>
          </button>

          <button
            type="button"
            className={`sidebar-action-item ${searchOpen ? "is-active" : ""}`}
            onClick={() => {
              setSearchOpen((prev) => {
                if (prev) setSearchQuery("");
                return !prev;
              });
            }}
          >
            <Search size={16} />
            <span>Search</span>
          </button>

          {searchOpen && (
            <div className="sidebar-search-box">
              <input
                ref={searchInputRef}
                type="text"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
                placeholder="Search recent chats…"
                aria-label="Search recent chats"
              />
              {searchQuery && (
                <button
                  type="button"
                  className="sidebar-search-clear"
                  onClick={() => setSearchQuery("")}
                  aria-label="Clear search"
                >
                  <X size={13} />
                </button>
              )}
            </div>
          )}
        </nav>

        <div className="sidebar-history">
          <div className="sidebar-section-label">Recent Chats</div>

          {visibleThreads.length === 0 ? (
            <div className="sidebar-empty-history">
              {normalizedQuery ? "No matching chats" : "No chat history yet"}
            </div>
          ) : (
            <ul className="sidebar-thread-list">
              {visibleThreads.map((thread) => {
                const isActive = thread.id === activeThreadId;
                return (
                  <li key={thread.id} className="sidebar-thread-row">
                    <button
                      type="button"
                      className={`sidebar-thread-btn ${isActive ? "is-active" : ""}`}
                      disabled={busy}
                      onClick={() => {
                        onSelectThread(thread.id);
                        onCloseMobile();
                      }}
                      title={thread.title}
                    >
                      <MessageSquare size={14} className="thread-icon" />
                      <span className="thread-title">{thread.title}</span>
                    </button>
                    <button
                      type="button"
                      className="thread-delete-btn"
                      onClick={(e) => {
                        e.stopPropagation();
                        onDeleteThread(thread.id);
                      }}
                      title="Delete chat"
                      aria-label={`Delete ${thread.title}`}
                    >
                      <Trash2 size={13} />
                    </button>
                  </li>
                );
              })}
            </ul>
          )}
        </div>

        <div className="sidebar-footer">
          <div className="sidebar-account" title={email || "Connected"}>
            <span className="status-dot" aria-hidden="true" />
            <span className="sidebar-account-email">{email || "Connected"}</span>
          </div>

          <SettingsMenu
            themeMode={themeMode}
            resolvedTheme={resolvedTheme}
            onChangeTheme={onChangeTheme}
            email={email}
            busy={busy}
            switchingAccount={switchingAccount}
            onSwitchAccount={onSwitchAccount}
            placement="top"
          />
        </div>
      </aside>
    </>
  );
};
