export type AuthStatus = {
  connected: boolean;
  email?: string | null;
  detail?: string;
  redirect?: string;
};

export type SyncStatus = {
  indexed_count: number;
  backfill_completed: boolean;
  last_synced_at: string | null;
};

export type ChatEmailOption = {
  id: string;
  gmail_url?: string | null;
  meeting_url?: string | null;
  subject: string;
  sender: string;
  receiver?: string | null;
  body_snippet?: string | null;
  received_at?: string | null;
  summary?: string | null;
  priority?: "Critical" | "High" | "Medium" | "Low" | null;
  requires_action?: boolean | null;
  requires_attention?: boolean | null;
  action_items?: string[];
};

export type SuggestedChoice = {
  label: string;
  prompt: string;
};

export type ChatResponse = {
  response: string;
  conversation_id?: string | null;
  email_options?: ChatEmailOption[];
  suggested_choices?: SuggestedChoice[];
  referenced_email_ids?: string[];
  used_recent_window?: boolean;
  auth_required?: boolean;
  detail?: string;
};

export type ConversationHistoryMessage = {
  id: string;
  role: "user" | "assistant";
  text: string;
  created_at?: string | null;
  email_options?: ChatEmailOption[];
  suggested_choices?: SuggestedChoice[];
  referenced_email_ids?: string[];
};

export type ConversationHistoryResponse = {
  conversation_id: string;
  messages: ConversationHistoryMessage[];
};

export type Message = {
  id: string;
  role: "user" | "assistant";
  text: string;
  time: Date;
  emailOptions?: ChatEmailOption[];
  suggestedChoices?: SuggestedChoice[];
  referencedEmailIds?: string[];
  isError?: boolean;
  retryPrompt?: string;
  retryFilterId?: "important_unread";
};

export type ThemeMode = "system" | "light" | "dark";
