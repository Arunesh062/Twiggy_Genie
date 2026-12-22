export type Diet = "veg" | "jain" | "eggetarian" | "nonveg";

export const CITIES = [
  "Bengaluru",
  "Mumbai",
  "Delhi",
  "Hyderabad",
  "Pune",
  "Chennai",
] as const;

export const ALLERGENS = [
  "dairy",
  "egg",
  "gluten",
  "peanut",
  "shellfish",
  "soy",
  "tree_nut",
] as const;

export const DIETS: { value: Diet; label: string; desc: string }[] = [
  { value: "veg", label: "Veg", desc: "Vegetarian (no meat, fish, or egg)" },
  { value: "jain", label: "Jain", desc: "Jain-friendly vegetarian only" },
  { value: "eggetarian", label: "Eggetarian", desc: "Vegetarian + egg dishes" },
  { value: "nonveg", label: "Non-veg", desc: "All dishes (allergens still blocked)" },
];

export interface User {
  id: string;
  email: string;
  name: string;
  diet: Diet;
  allergens: string[];
  city: string;
  lat: number | null;
  lng: number | null;
  address: string | null;
  budget: number | null;
  created_at: string;
}

export interface AuthResponse {
  access_token: string;
  token_type: "bearer";
  expires_at: string;
  user: User;
}

export interface CartItem {
  dish_id: string;
  name: string;
  quantity: number;
  unit_price: number;
  line_total: number;
  veg_type: string | null;
  jain_friendly: boolean | null;
  allergens: string[] | null;
  prep_minutes: number;
  is_safe_for_user: boolean;
  blocked_reasons: string[];
}

export interface Cart {
  restaurant_id: string | null;
  restaurant_name: string | null;
  restaurant_is_open: boolean | null;
  items: CartItem[];
  item_count: number;
  subtotal: number;
  delivery_fee: number;
  tax: number;
  total_amount: number;
  prep_minutes: number | null;
  travel_minutes: number | null;
  eta_minutes: number | null;
  budget: number | null;
  exceeds_budget: boolean;
  requires_high_value_confirm: boolean;
  is_orderable: boolean;
  warnings: string[];
}

export interface OrderPreview {
  confirmation_id: string;
  expires_at: string;
  restaurant_id: string;
  restaurant_name: string;
  items: {
    dish_id: string;
    name: string;
    quantity: number;
    unit_price: number;
    line_total: number;
  }[];
  subtotal: number;
  delivery_fee: number;
  tax: number;
  total_amount: number;
  delivery_address: string | null;
  prep_minutes: number;
  travel_minutes: number;
  eta_minutes: number;
  budget: number | null;
  exceeds_budget: boolean;
  requires_high_value_confirm: boolean;
  warnings: string[];
}

export type OrderStatus =
  | "PLACED"
  | "ACCEPTED"
  | "PREPARING"
  | "OUT_FOR_DELIVERY"
  | "DELIVERED"
  | "CANCELLED";

export interface Order {
  order_id: string;
  confirmation_id: string;
  restaurant_id: string;
  restaurant_name: string;
  status: OrderStatus;
  lifecycle_stages: string[];
  items: {
    dish_id: string;
    name: string;
    quantity: number;
    unit_price: number;
    line_total: number;
  }[];
  subtotal: number;
  delivery_fee: number;
  tax: number;
  total_amount: number;
  delivery_address: string | null;
  prep_minutes: number;
  eta_minutes: number;
  placed_at: string;
  cancelled_at: string | null;
  can_cancel: boolean;
}

export interface ToolTraceEntry {
  id: string;
  name: string;
  args: Record<string, unknown>;
  is_error?: boolean;
  result?: unknown;
  done: boolean;
}

export interface ConversationSummary {
  id: string;
  title: string | null;
  has_pending_preview: boolean;
  pending_requires_high_value: boolean;
  pending_high_value_confirmed: boolean;
  updated_at: string;
  created_at: string;
}

export interface ConversationDetail {
  id: string;
  title: string | null;
  has_pending_preview: boolean;
  pending_preview: OrderPreview | null;
  pending_requires_high_value: boolean;
  pending_high_value_confirmed: boolean;
  messages: {
    id: string;
    role: "user" | "assistant" | "tool";
    content: string | null;
    tool_calls: { id: string; name: string; args: Record<string, unknown> }[] | null;
    tool_name: string | null;
    tool_result: Record<string, unknown> | null;
    created_at: string;
  }[];
}
