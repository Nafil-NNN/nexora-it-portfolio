import type { Account } from '../api/types.ts'

const BADGE = 'inline-block rounded-full px-2.5 py-0.5 text-xs font-semibold whitespace-nowrap'

/** Said in words; colour only supports them. */
export function AccountState({ account }: { account: Account }) {
  return (
    <span className="inline-flex flex-wrap gap-1.5">
      <span
        className={`${BADGE} ${account.is_active ? 'bg-resolved-tint text-resolved-ink' : 'bg-urgent-tint text-urgent-ink'}`}
      >
        {account.is_active ? 'Active' : 'Inactive'}
      </span>
      {account.must_change_password && (
        <span className={`${BADGE} bg-progress-tint text-progress-ink`}>Temporary password</span>
      )}
    </span>
  )
}
