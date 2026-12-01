// Written by hand to match the API (the OpenAPI document has no request bodies, so types cannot
// be generated). contract.ts lists the response fields and a browser test compares that list
// with the running API.

export type Role = 'employee' | 'it_support' | 'admin'
export type TicketStatus = 'open' | 'in_progress' | 'resolved' | 'closed'
export type Priority = 'low' | 'medium' | 'high' | 'urgent'

/** The signed-in account, from sign-in, change-password and /auth/me. */
export interface SessionUser {
  id: number
  email: string
  full_name: string
  role: Role
  must_change_password: boolean
}

export interface SignedIn {
  user: SessionUser
  csrf_token: string
  /** Names this session. Sent back with every request made under it. */
  session_ref: string
}

/** An account as an administrator sees it. */
export interface Account {
  id: number
  email: string
  full_name: string
  role: Role
  is_active: boolean
  must_change_password: boolean
}

export interface Person {
  id: number
  full_name: string
}

export interface Ticket {
  id: number
  title: string
  description: string
  priority: Priority
  status: TicketStatus
  requester: Person
  assignee: Person | null
  version: number
  created_at: string
  updated_at: string
  resolved_at: string | null
  closed_at: string | null
}

export interface Page<T> {
  items: T[]
  page: number
  page_size: number
  total: number
}

export interface Dashboard {
  by_status: Record<TicketStatus, number>
  total: number
  /** Administrators only; left out of the response for everyone else. */
  unassigned?: number
}

export interface Health {
  status: string
}

export interface LoginRequest {
  email: string
  password: string
}

/** A demonstration account that may be entered without a password. */
export interface DemoAccount {
  role: Role
  full_name: string
}

export interface DemoAccounts {
  accounts: DemoAccount[]
}

export interface ChangePasswordRequest {
  current_password: string
  new_password: string
}

export interface CreateTicketRequest {
  title: string
  description: string
  priority: Priority
}

export interface AssignRequest {
  assignee_id: number | null
  version: number
}

export interface StatusRequest {
  status: TicketStatus
  version: number
  note?: string | null
}

export interface CreateAccountRequest {
  email: string
  full_name: string
  role: Role
  temporary_password: string
}

export interface UpdateAccountRequest {
  full_name?: string
  role?: Role
  is_active?: boolean
  temporary_password?: string
}

export interface ResetPasswordRequest {
  temporary_password: string
}
