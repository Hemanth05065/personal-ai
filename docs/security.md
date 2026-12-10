# Security operations

Authentication is enabled by default. First launch presents a local
administrator bootstrap. Passwords use salted scrypt hashes. Sessions are
random, hashed in storage, bound to a trusted device token, expire after 12
hours by default, and use HttpOnly SameSite=Strict cookies. Cookie-authenticated
state changes require a separate CSRF token.

Use TLS and `ASSISTANT_SECURE_COOKIES=true` beyond localhost. A service API key
bypasses cookie/CSRF only for configured automation and is an administrator
credential.

## Incident response

Emergency stop cancels planned, running, and approval-waiting tasks/tool calls,
denies pending approvals, and invalidates unused grants. New operations are
denied until an administrator explicitly resumes. Both events enter the
tamper-evident audit chain.

If the audit chain reports `TAMPERED`, stop the service, preserve the database
and `.security/audit.key`, investigate offline, rotate credentials, and do not
resume autonomous actions until the cause is understood.

## Backup and recovery

On Windows `master.key` is wrapped with DPAPI, so it opens only for the Windows
account that created it. A copy on another computer, or after an administrator
resets your password, can't be opened. Encrypted backups cover this:

```powershell
.venv\Scripts\python.exe -m backend.backup setup
```

`setup` asks for a backup passphrase (12+ characters, typed at a hidden prompt, never
stored). After that the running assistant saves a backup every
`ASSISTANT_BACKUP_EVERY_HOURS` (24) to `ASSISTANT_BACKUP_DIR` (`backups/`) and keeps
the newest `ASSISTANT_BACKUP_KEEP` (14). Point the folder at another drive or a USB
stick: a backup on the same disk doesn't survive that disk failing.

Each `.paibackup` file holds the database, `master.key` and `audit.key`:
- **Encryption:** AES-256-GCM with a random backup key. That key is stored in the
  file encrypted with your passphrase (scrypt, n=2^17, r=8, p=1), so only the file and
  the passphrase are needed to restore, on any computer.
- **Scheduled backups:** they don't ask for the passphrase, because a second copy of
  the backup key is kept encrypted with the master key.
- **No plain copy on disk:** the database is copied in memory, never as a plain
  temporary file.
- **Tamper check:** any change to the file is detected when it's opened.

Other commands: `create` (now), `list`, `verify FILE` (opens it and checks the
database), and `restore FILE`. Stop the assistant before `restore`; it keeps the
current database as `assistant.db.before-restore`. Running `setup` again changes the
passphrase for new backups; older ones still need the old passphrase.

Without the passphrase a backup can't be opened by anyone, including you. Never
commit `.security`, `.env`, databases, or backups.

## Secret handling

Vault values use Fernet authenticated encryption. APIs return metadata only,
never plaintext or ciphertext. Security details are redacted before logging.
Secrets are not injected into model prompts. Prefer an externally provided
`ASSISTANT_MASTER_KEY` for production.

## Limitations

- Pattern-based injection detection is defense in depth, not proof that content
  is benign. Untrusted text is also isolated and cannot authorize tools.
- Native Windows OpenShell MXC is not treated as production-qualified. No
  arbitrary command tool exists and sandbox-required execution fails closed.
- OPA is optional in native development, but Docker requires it. Enable
  `ASSISTANT_OPA_REQUIRED=true` wherever OPA is an authorization dependency.
- A local administrator can access database/key files; OS and disk security are
  still required.
