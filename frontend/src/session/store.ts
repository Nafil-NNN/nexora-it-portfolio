// The session, kept in memory only. Nothing here is written to browser storage; the session
// cookie is HttpOnly. The CSRF token and the session reference never leave this object except
// as request headers.
//
// One rule covers every doubt about who is signed in, or whether anyone is (a tab is shown
// again, another tab says something changed, the API refuses a token, a sign-in, sign-out or
// password change is under way): the session is fenced. `check` is then not 'confirmed', pages
// are hidden, nothing of the user is started and nobody is signed in, and `generation` has
// moved on, so an answer still on its way is dropped. No request is ever sent twice by itself.
//
// A check says who the browser is signed in as when it is answered. It does not say what became
// of a request that got no answer: that one may have been carried out, or may still be.
//
// The cookie is shared by all tabs. Every request made under a session therefore names it, and
// the API refuses one that names another session (409 SESSION_MISMATCH). What this cannot
// cover: what is already shown stays until this tab asks, is told or is shown again.

import type { Send, SendOptions } from '../api/client.ts'
import { ApiError, isRefusal } from '../api/errors.ts'
import * as api from '../api/operations.ts'
import type {
  ChangePasswordRequest,
  DemoAccount,
  LoginRequest,
  Role,
  SessionUser,
  SignedIn,
} from '../api/types.ts'
import { StaleError } from './stale.ts'

/**
 * 'checking': asking who is signed in. 'changing': this tab is signing in, signing out or
 * changing the password. 'failed': the question got no usable answer. Only 'confirmed' may be
 * acted on, with or without an account.
 */
export type Check = 'confirmed' | 'checking' | 'changing' | 'failed'

export type SessionState =
  | { status: 'loading' }
  | { status: 'unreachable' }
  | { status: 'signed-out'; reason: 'none' | 'ended' | 'signed-out'; check: Check }
  /** `epoch` moves on with every new session: what was read under an earlier one is stale. */
  | { status: 'must-change-password' | 'ready'; user: SessionUser; check: Check; epoch: number }

/** How tabs of one browser tell each other to look at the session again. No data is sent. */
export interface TabChannel {
  announce(): void
  listen(onChange: () => void): () => void
}

/** The session is being checked or changed. Nothing was sent. */
export class BusyError extends Error {
  constructor() {
    super('The session is being checked or changed. Nothing was sent.')
    this.name = 'BusyError'
  }
}

type EndReason = 'ended' | 'signed-out'

/** Whose pages, unsent text and notices these are. Null when no account is known. */
export const ownerOf = (state: SessionState): string | null =>
  'user' in state ? `${state.user.id}:${state.user.role}` : null

/** What a check found out. `error` is set if it did not get an account. */
interface Verdict {
  error?: unknown
}

const isUnauthenticated = (error: unknown) => isRefusal(error, 401, 'UNAUTHENTICATED')
const isUncertain = (error: unknown) => error instanceof ApiError && error.uncertain

export class SessionStore {
  private readonly send: Send
  private state: SessionState = { status: 'loading' }
  private csrfToken: string | null = null
  private sessionRef: string | null = null
  private epoch = 0
  private generation = 0
  /** Only the newest check is acted on. */
  private checkNumber = 0
  private pendingCheck: Promise<Verdict> | null = null
  /** A sign-in, sign-out or password change is running. */
  private busy = false
  /** Another tab reported a change while this one was busy. */
  private deferred = false
  private endReason: EndReason = 'ended'
  private channel: TabChannel | null = null
  private readonly listeners = new Set<() => void>()

  constructor(send: Send) {
    this.send = send
  }

  getState = (): SessionState => this.state

  subscribe = (listener: () => void): (() => void) => {
    this.listeners.add(listener)
    return () => this.listeners.delete(listener)
  }

  connect(channel: TabChannel): () => void {
    this.channel = channel
    const stop = channel.listen(() => void this.changedElsewhere())
    return () => {
      stop()
      if (this.channel === channel) this.channel = null
    }
  }

  /**
   * Ask the API who is signed in. What is known now is fenced until the answer is there.
   * Does nothing while this tab is itself changing the session.
   */
  async refresh(): Promise<void> {
    if (this.busy) return
    this.fence('checking')
    await this.check()
  }

  async retry(): Promise<void> {
    if (this.state.status === 'unreachable') this.set({ status: 'loading' })
    await this.refresh()
  }

  /**
   * The tab became visible again. This request counts as activity, so it extends the idle
   * time of a session that is still alive.
   */
  async revisit(): Promise<void> {
    if (this.state.status !== 'loading') await this.refresh()
  }

  /** Another tab signed in or out, or changed the password. */
  async changedElsewhere(): Promise<void> {
    if (this.busy) {
      this.deferred = true // looked at as soon as this tab's own change has finished
      return
    }
    await this.refresh()
  }

  /** Only when the latest check, or this tab's own sign-out, left no doubt that nobody is. */
  async signIn(credentials: LoginRequest): Promise<void> {
    await this.enter(api.login(credentials))
  }

  /** The demonstration's password-free sign-in. The API decides whether and as whom. */
  async signInDemo(role: Role): Promise<void> {
    await this.enter(api.demoLogin(role))
  }

  /** The accounts that offers, none if it is off. Says nothing about the session. */
  async demoAccounts(): Promise<DemoAccount[]> {
    return (await this.send(api.demoAccounts())).accounts
  }

  private async enter(operation: api.Operation<SignedIn>): Promise<void> {
    if (this.state.status !== 'signed-out') throw new BusyError()
    await this.transition('ended', async () => {
      this.accept(await this.send(operation))
      this.channel?.announce()
    })
  }

  async changePassword(request: ChangePasswordRequest): Promise<void> {
    await this.transition('ended', async () => {
      this.accept(await this.perform(api.changePassword(request), {}, true))
      this.channel?.announce()
    })
  }

  /**
   * Resolves when this browser is found to have no session. After an answer that leaves that
   * open, the session is checked: the request is never sent a second time by itself.
   */
  async signOut(): Promise<void> {
    try {
      await this.transition('signed-out', async () => {
        try {
          await this.perform(api.logout(), {}, true)
        } catch (error) {
          if (!isUnauthenticated(error)) throw error
        }
        if (!this.isSignedOut()) this.end('signed-out')
        this.channel?.announce()
      })
    } catch (error) {
      // The check after an unclear answer found no session, which is what was asked for. It
      // does not show that this request is what ended it.
      if (!(isUncertain(error) && this.isSignedOut())) throw error
    }
  }

  /** Any other request of the signed-in user. Refused while the session is fenced. */
  call<Result>(operation: api.Operation<Result>, options: { signal?: AbortSignal } = {}): Promise<Result> {
    return this.perform(operation, options)
  }

  /** `own` marks the request of the running transition, which the fence is there to protect. */
  private async perform<Result>(
    operation: api.Operation<Result>,
    { signal }: { signal?: AbortSignal },
    own = false,
  ): Promise<Result> {
    if (this.state.status !== 'ready' && this.state.status !== 'must-change-password') {
      throw new StaleError()
    }
    if (!own && this.state.check !== 'confirmed') throw new BusyError()
    const { user, status } = this.state
    const generation = this.generation
    const changes = operation.method !== 'GET'
    // Taken now, with the generation: the request is for this session and no later one.
    const options: SendOptions = { signal, sessionRef: this.sessionRef ?? undefined }
    if (changes) options.csrfToken = this.csrfToken ?? undefined

    try {
      const result = await this.send(operation, options)
      if (generation !== this.generation) throw new StaleError(changes)
      return result
    } catch (error) {
      if (error instanceof StaleError) throw error
      if (generation !== this.generation) throw new StaleError(changes && isUncertain(error))
      if (isUnauthenticated(error)) {
        if (!this.isSignedOut()) this.end(this.endReason)
      } else if (
        isRefusal(error, 409, 'SESSION_MISMATCH') ||
        (changes && isRefusal(error, 403, 'CSRF_FAILED'))
      ) {
        await this.checkRefusedSession({ id: user.id, role: user.role, status }, own)
      } else if (!own && isRefusal(error, 403, 'PASSWORD_CHANGE_REQUIRED')) {
        await this.refresh()
      }
      throw error
    }
  }

  /**
   * A refused reference or token means the session is no longer the one the request was meant
   * for, also if the account is the same. Nothing was done and nothing is sent again: the user
   * has to ask once more. Looks who is signed in, and throws if the refusal no longer concerns
   * them.
   */
  private async checkRefusedSession(
    before: { id: number; role: SessionUser['role']; status: SessionState['status'] },
    own: boolean,
  ): Promise<void> {
    if (!own) this.fence('checking')
    const verdict = await this.check()
    const now = this.getState()
    if (!('user' in now)) {
      throw isUnauthenticated(verdict.error) ? verdict.error : new StaleError()
    }
    const same = now.user.id === before.id && now.user.role === before.role && now.status === before.status
    if (verdict.error === undefined && !same) throw new StaleError()
  }

  /**
   * One sign-in, sign-out or password change at a time. Everything started before it is
   * invalidated, and after an unclear outcome the session is checked before anything else.
   */
  private async transition(endReason: EndReason, task: () => Promise<void>): Promise<void> {
    if (this.busy) throw new BusyError()
    // Nothing is sent, for an account or to get one, while who is signed in is in doubt.
    if ('check' in this.state && this.state.check !== 'confirmed') throw new BusyError()
    this.busy = true
    this.endReason = endReason
    this.fence('changing')
    try {
      await task()
    } catch (error) {
      if (isUncertain(error)) {
        this.channel?.announce() // the shared cookie may have changed
        await this.check()
      }
      throw error
    } finally {
      this.busy = false
      this.endReason = 'ended'
      if (this.deferred) {
        this.deferred = false
        void this.changedElsewhere() // fences at once, so nothing is shown in between
      }
      if ('check' in this.state && this.state.check === 'changing') {
        this.set({ ...this.state, check: 'confirmed' })
      }
    }
  }

  /** Read afresh: what was true before an await may not be true after it. */
  private isSignedOut(): boolean {
    return this.state.status === 'signed-out'
  }

  /** Stop acting on what is known about the session until it is confirmed again. */
  private fence(check: 'checking' | 'changing'): void {
    this.generation += 1
    if ('check' in this.state && this.state.check !== check) this.set({ ...this.state, check })
  }

  /** Ask who is signed in. Resolves when the newest check has answered. */
  private check(): Promise<Verdict> {
    const mine = ++this.checkNumber
    const answered = this.send(api.me()).then(
      (signedIn): Verdict => {
        if (mine === this.checkNumber) this.accept(signedIn)
        return {}
      },
      (error: unknown): Verdict => {
        if (mine === this.checkNumber) this.checkFailed(error)
        return { error }
      },
    )
    const settled: Promise<Verdict> = answered.then((verdict) => {
      if (this.pendingCheck === settled) {
        this.pendingCheck = null
        return verdict
      }
      // Overtaken: by a newer check, whose verdict counts, or by a change of the session.
      return this.pendingCheck ?? verdict
    })
    this.pendingCheck = settled
    return settled
  }

  private checkFailed(error: unknown): void {
    if (isUnauthenticated(error)) {
      if ('user' in this.state) {
        this.end(this.endReason)
        return
      }
      const reason = this.state.status === 'signed-out' ? this.state.reason : 'none'
      this.set({ status: 'signed-out', reason, check: this.busy ? 'changing' : 'confirmed' })
      return
    }
    // Not knowing is not the same as being signed out, or as still being the same account.
    if ('check' in this.state) this.set({ ...this.state, check: 'failed' })
    else this.set({ status: 'unreachable' })
  }

  private accept({ user, csrf_token, session_ref }: SignedIn): void {
    const status = user.must_change_password ? 'must-change-password' : 'ready'
    const before = 'user' in this.state ? this.state : null
    // No work to invalidate here: a signed-in session is fenced before it is asked about, so
    // nothing started under another account or an earlier session is still current.
    this.csrfToken = csrf_token
    if (session_ref !== this.sessionRef) this.epoch += 1
    this.sessionRef = session_ref
    const epoch = this.epoch
    const check: Check = this.busy ? 'changing' : 'confirmed'
    const same =
      before !== null &&
      before.status === status &&
      before.check === check &&
      before.epoch === epoch &&
      JSON.stringify(before.user) === JSON.stringify(user)
    if (!same) this.set({ status, user, check, epoch })
  }

  private end(reason: EndReason): void {
    this.generation += 1
    this.csrfToken = null
    this.sessionRef = null
    this.set({ status: 'signed-out', reason, check: 'confirmed' })
  }

  private set(state: SessionState): void {
    this.state = state
    for (const listener of this.listeners) listener()
  }
}
