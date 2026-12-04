import React, { useCallback, useEffect, useState } from "react";
import {
  Check,
  LoaderCircle,
  Plus,
  RotateCcw,
  ShieldAlert,
  SlidersHorizontal,
  Sparkles,
  UserCheck,
  VolumeX,
  X,
} from "lucide-react";
import type { UserPreferenceRule, UserPreferences } from "../types";

interface PreferencesDrawerProps {
  isOpen: boolean;
  onClose: () => void;
  email?: string | null;
  busy?: boolean;
}

function formatRuleBadge(rule: UserPreferenceRule): string {
  if (rule.rule_type === "exclude_sender") return `Skip sender: ${rule.target_pattern}`;
  if (rule.rule_type === "exclude_keyword") return `Skip topic: ${rule.target_pattern}`;
  if (rule.rule_type === "priority_override") {
    return `${rule.target_pattern} → ${rule.priority_level || "Low"}`;
  }
  return rule.target_pattern;
}

export const PreferencesDrawer: React.FC<PreferencesDrawerProps> = ({
  isOpen,
  onClose,
  email,
  busy = false,
}) => {
  const [preferences, setPreferences] = useState<UserPreferences | null>(null);
  const [loading, setLoading] = useState(false);
  const [savingProfile, setSavingProfile] = useState(false);
  const [profileSaved, setProfileSaved] = useState(false);
  const [addingRule, setAddingRule] = useState(false);
  const [mutingSender, setMutingSender] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState("");

  // Editable profile state
  const [importanceRubric, setImportanceRubric] = useState("");
  const [vipSenders, setVipSenders] = useState("");
  const [focusTopics, setFocusTopics] = useState("");
  const [preferredStyle, setPreferredStyle] = useState("");

  // New rule state
  const [ruleType, setRuleType] = useState<UserPreferenceRule["rule_type"]>("exclude_sender");
  const [targetPattern, setTargetPattern] = useState("");
  const [priorityLevel, setPriorityLevel] = useState<"Critical" | "High" | "Medium" | "Low">("High");

  const syncFormFromPreferences = useCallback((data: UserPreferences) => {
    setPreferences(data);
    setImportanceRubric(data.profile?.importance_rubric || "");
    setVipSenders(data.profile?.vip_senders || "");
    setFocusTopics(data.profile?.focus_topics || "");
    setPreferredStyle(data.profile?.preferred_style || "");
  }, []);

  const loadPreferences = useCallback(async () => {
    if (!email) return;
    setLoading(true);
    setErrorMsg("");
    try {
      const response = await fetch("/agent/preferences", { cache: "no-store" });
      if (!response.ok) {
        throw new Error(`Could not load preferences (${response.status}).`);
      }
      const data = (await response.json()) as UserPreferences;
      syncFormFromPreferences(data);
    } catch (caught) {
      setErrorMsg(caught instanceof Error ? caught.message : "Could not load preferences.");
    } finally {
      setLoading(false);
    }
  }, [email, syncFormFromPreferences]);

  useEffect(() => {
    if (isOpen && email) {
      void loadPreferences();
    }
  }, [isOpen, email, loadPreferences]);

  useEffect(() => {
    if (!isOpen) return;
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === "Escape") {
        onClose();
      }
    }
    document.addEventListener("keydown", handleKeyDown);
    return () => document.removeEventListener("keydown", handleKeyDown);
  }, [isOpen, onClose]);

  async function saveProfilePayload(overrides?: {
    importance_rubric?: string | null;
    vip_senders?: string | null;
    focus_topics?: string | null;
    preferred_style?: string | null;
  }) {
    if (savingProfile || busy) return;
    setSavingProfile(true);
    setErrorMsg("");
    setProfileSaved(false);
    try {
      const payload = {
        importance_rubric:
          overrides && "importance_rubric" in overrides
            ? overrides.importance_rubric
            : importanceRubric.trim() || null,
        vip_senders:
          overrides && "vip_senders" in overrides ? overrides.vip_senders : vipSenders.trim() || null,
        focus_topics:
          overrides && "focus_topics" in overrides ? overrides.focus_topics : focusTopics.trim() || null,
        preferred_style:
          overrides && "preferred_style" in overrides
            ? overrides.preferred_style
            : preferredStyle.trim() || null,
      };
      const response = await fetch("/agent/preferences", {
        method: "PUT",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!response.ok) {
        throw new Error(`Failed to save preferences (${response.status}).`);
      }
      const data = (await response.json()) as UserPreferences;
      syncFormFromPreferences(data);
      setProfileSaved(true);
      window.setTimeout(() => setProfileSaved(false), 2200);
    } catch (caught) {
      setErrorMsg(caught instanceof Error ? caught.message : "Could not save preferences.");
    } finally {
      setSavingProfile(false);
    }
  }

  async function handleAddRule(e: React.FormEvent) {
    e.preventDefault();
    const cleanTarget = targetPattern.trim();
    if (!cleanTarget || addingRule || busy) return;
    setAddingRule(true);
    setErrorMsg("");
    try {
      const response = await fetch("/agent/preferences/rules", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          rule_type: ruleType,
          target_pattern: cleanTarget,
          priority_level: ruleType === "priority_override" ? priorityLevel : null,
        }),
      });
      if (!response.ok) {
        throw new Error(`Could not add rule (${response.status}).`);
      }
      const data = (await response.json()) as UserPreferences;
      syncFormFromPreferences(data);
      setTargetPattern("");
    } catch (caught) {
      setErrorMsg(caught instanceof Error ? caught.message : "Could not add rule.");
    } finally {
      setAddingRule(false);
    }
  }

  async function handleDeleteRule(rule?: UserPreferenceRule) {
    setErrorMsg("");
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
      if (!response.ok) {
        throw new Error(`Could not remove rule (${response.status}).`);
      }
      const data = (await response.json()) as UserPreferences;
      syncFormFromPreferences(data);
    } catch (caught) {
      setErrorMsg(caught instanceof Error ? caught.message : "Could not update rules.");
    }
  }

  async function handleQuickMute(senderEmail: string) {
    if (!senderEmail || mutingSender || busy) return;
    setMutingSender(senderEmail);
    setErrorMsg("");
    try {
      const response = await fetch("/agent/preferences/rules", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          rule_type: "exclude_sender",
          target_pattern: senderEmail,
          priority_level: null,
        }),
      });
      if (!response.ok) {
        throw new Error(`Could not mute ${senderEmail}.`);
      }
      const data = (await response.json()) as UserPreferences;
      syncFormFromPreferences(data);
    } catch (caught) {
      setErrorMsg(caught instanceof Error ? caught.message : "Could not mute sender.");
    } finally {
      setMutingSender(null);
    }
  }

  if (!isOpen) return null;

  const rules = preferences?.rules || [];
  const learnedSenders = preferences?.learned_senders || [];
  const defaultRubric = preferences?.default_rubric || "";
  const usingGlobalDefault = !importanceRubric.trim();
  const excludedTargets = new Set(
    rules.filter((r) => r.rule_type === "exclude_sender").map((r) => r.target_pattern.toLowerCase())
  );

  return (
    <div className="drawer-backdrop" role="presentation" onClick={onClose}>
      <aside
        className="preferences-drawer"
        role="dialog"
        aria-modal="true"
        aria-label="Importance Rubric and Preferences"
        onClick={(e) => e.stopPropagation()}
      >
        <div className="drawer-header">
          <div className="drawer-title-group">
            <span className="drawer-title-icon">
              <SlidersHorizontal size={15} />
            </span>
            <div>
              <h2>Importance &amp; Rules</h2>
              <p>Shape what stays top-priority and what gets filtered out</p>
            </div>
          </div>
          <button
            type="button"
            className="drawer-close-button"
            onClick={onClose}
            aria-label="Close preferences drawer"
            title="Close (Esc)"
          >
            <X size={16} />
          </button>
        </div>

        <div className="drawer-body">
          {errorMsg && (
            <div className="drawer-error" role="status">
              <ShieldAlert size={14} />
              <span>{errorMsg}</span>
            </div>
          )}

          {loading && !preferences ? (
            <div className="drawer-loading">
              <LoaderCircle size={16} className="spin" />
              <span>Loading preferences…</span>
            </div>
          ) : (
            <>
              {/* Profile Preferences & Rubric */}
              <section className="drawer-section">
                <div className="drawer-section-header">
                  <label htmlFor="pref-rubric-input">
                    <Sparkles size={13} />
                    <span>Importance Rubric</span>
                  </label>
                  <span className={`rubric-mode-badge ${usingGlobalDefault ? "is-default" : "is-custom"}`}>
                    {usingGlobalDefault ? "Global default active" : "Custom rubric"}
                  </span>
                </div>
                <textarea
                  id="pref-rubric-input"
                  className="drawer-textarea"
                  rows={3}
                  maxLength={600}
                  value={importanceRubric}
                  onChange={(e) => setImportanceRubric(e.target.value)}
                  placeholder={defaultRubric || "Describe which emails matter most to you…"}
                />
                <div className="drawer-field-actions">
                  <span className="drawer-hint">
                    Leave blank to use the built-in global rubric.
                  </span>
                  <div className="drawer-inline-links">
                    {usingGlobalDefault && defaultRubric && (
                      <button
                        type="button"
                        className="drawer-text-link"
                        onClick={() => setImportanceRubric(defaultRubric)}
                      >
                        Customize default
                      </button>
                    )}
                    {!usingGlobalDefault && (
                      <button
                        type="button"
                        className="drawer-text-link"
                        onClick={() => void saveProfilePayload({ importance_rubric: null })}
                        disabled={savingProfile || busy}
                      >
                        <RotateCcw size={11} />
                        <span>Use global default</span>
                      </button>
                    )}
                  </div>
                </div>

                <div className="drawer-field">
                  <label htmlFor="pref-vip-input">VIP Domains &amp; Senders</label>
                  <input
                    id="pref-vip-input"
                    type="text"
                    className="drawer-input"
                    maxLength={400}
                    value={vipSenders}
                    onChange={(e) => setVipSenders(e.target.value)}
                    placeholder="e.g. hr@company.com, @university.edu, @stripe.com"
                  />
                  <span className="drawer-hint">
                    Comma-separated emails or @domains that always rank High+ and pass ingest filtering.
                  </span>
                </div>

                <div className="drawer-field">
                  <label htmlFor="pref-focus-input">Focus Topics</label>
                  <input
                    id="pref-focus-input"
                    type="text"
                    className="drawer-input"
                    maxLength={300}
                    value={focusTopics}
                    onChange={(e) => setFocusTopics(e.target.value)}
                    placeholder="e.g. internships, fee receipts, interviews"
                  />
                </div>

                <div className="drawer-field">
                  <label htmlFor="pref-style-input">Reply Style</label>
                  <input
                    id="pref-style-input"
                    type="text"
                    className="drawer-input"
                    maxLength={80}
                    value={preferredStyle}
                    onChange={(e) => setPreferredStyle(e.target.value)}
                    placeholder="e.g. Concise bullet points, deadlines first"
                  />
                </div>

                <button
                  type="button"
                  className="primary-button drawer-save-button"
                  onClick={() => void saveProfilePayload()}
                  disabled={savingProfile || busy}
                >
                  {savingProfile ? (
                    <LoaderCircle size={14} className="spin" />
                  ) : profileSaved ? (
                    <Check size={14} />
                  ) : null}
                  <span>
                    {savingProfile ? "Saving…" : profileSaved ? "Preferences saved" : "Save preferences"}
                  </span>
                </button>
              </section>

              {/* Saved Rules */}
              <section className="drawer-section drawer-divider">
                <div className="drawer-section-header">
                  <span>Saved Rules</span>
                  {rules.length > 0 && (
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

                <form className="drawer-rule-form" onSubmit={(e) => void handleAddRule(e)}>
                  <div className="drawer-rule-row">
                    <select
                      aria-label="Rule type"
                      className="drawer-select"
                      value={ruleType}
                      onChange={(e) => setRuleType(e.target.value as UserPreferenceRule["rule_type"])}
                    >
                      <option value="exclude_sender">Skip sender</option>
                      <option value="exclude_keyword">Skip keyword</option>
                      <option value="priority_override">Priority override</option>
                    </select>

                    {ruleType === "priority_override" && (
                      <select
                        aria-label="Priority level"
                        className="drawer-select drawer-select-priority"
                        value={priorityLevel}
                        onChange={(e) =>
                          setPriorityLevel(e.target.value as "Critical" | "High" | "Medium" | "Low")
                        }
                      >
                        <option value="Critical">Critical</option>
                        <option value="High">High</option>
                        <option value="Medium">Medium</option>
                        <option value="Low">Low</option>
                      </select>
                    )}
                  </div>

                  <div className="drawer-rule-input-row">
                    <input
                      type="text"
                      className="drawer-input"
                      maxLength={80}
                      value={targetPattern}
                      onChange={(e) => setTargetPattern(e.target.value)}
                      placeholder={
                        ruleType === "exclude_sender"
                          ? "sender@domain.com or @domain.com"
                          : ruleType === "exclude_keyword"
                          ? "e.g. newsletter, webinar"
                          : "sender or topic keyword"
                      }
                    />
                    <button
                      type="submit"
                      className="drawer-add-button"
                      disabled={!targetPattern.trim() || addingRule || busy}
                    >
                      {addingRule ? <LoaderCircle size={14} className="spin" /> : <Plus size={14} />}
                      <span>Add</span>
                    </button>
                  </div>
                </form>

                {rules.length > 0 ? (
                  <div className="preference-chips">
                    {rules.map((rule) => (
                      <span
                        key={`${rule.rule_type}:${rule.target_pattern}`}
                        className="preference-chip"
                        title={formatRuleBadge(rule)}
                      >
                        <span className="preference-chip-text">{formatRuleBadge(rule)}</span>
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
                ) : (
                  <p className="drawer-empty-note">
                    No explicit rules yet. Add rules above or ask BridgeAI in chat (e.g. &ldquo;Ignore newsletters&rdquo;).
                  </p>
                )}
              </section>

              {/* Learned From Chat & Replies */}
              <section className="drawer-section drawer-divider">
                <div className="drawer-section-header">
                  <span className="drawer-label-inline">
                    <UserCheck size={13} />
                    <span>Learned From Chat &amp; Replies</span>
                  </span>
                  <span className="settings-hint tabular-nums">{learnedSenders.length}</span>
                </div>

                {learnedSenders.length > 0 ? (
                  <ul className="learned-sender-list">
                    {learnedSenders.map((sender) => {
                      const alreadyMuted = excludedTargets.has(sender.sender_email.toLowerCase());
                      return (
                        <li key={sender.sender_email} className="learned-sender-item">
                          <div className="learned-sender-info">
                            <strong title={sender.sender_email}>
                              {sender.display_name || sender.sender_email}
                            </strong>
                            {sender.display_name && (
                              <span className="learned-sender-email">{sender.sender_email}</span>
                            )}
                            <div className="learned-sender-pills">
                              {sender.sent_count > 0 && (
                                <span className="learned-pill">emailed {sender.sent_count}×</span>
                              )}
                              {sender.chat_focus_count > 0 && (
                                <span className="learned-pill">chatted {sender.chat_focus_count}×</span>
                              )}
                              <span className="learned-pill is-score tabular-nums">
                                +{sender.affinity_score.toFixed(2)}
                              </span>
                            </div>
                          </div>
                          <button
                            type="button"
                            className="learned-mute-button"
                            disabled={alreadyMuted || mutingSender === sender.sender_email || busy}
                            onClick={() => void handleQuickMute(sender.sender_email)}
                            title={alreadyMuted ? "Already muted" : `Mute ${sender.sender_email}`}
                          >
                            {mutingSender === sender.sender_email ? (
                              <LoaderCircle size={12} className="spin" />
                            ) : (
                              <VolumeX size={12} />
                            )}
                            <span>{alreadyMuted ? "Muted" : "Mute"}</span>
                          </button>
                        </li>
                      );
                    })}
                  </ul>
                ) : (
                  <p className="drawer-empty-note">
                    As you ask about emails in chat and reply in Gmail, BridgeAI learns which contacts matter to you.
                  </p>
                )}
              </section>
            </>
          )}
        </div>
      </aside>
    </div>
  );
};
