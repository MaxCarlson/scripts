<!-- version: 0.2.0 -->
# Windows Manager

Native Windows settings inspection and explicit configuration CLI. Version 0.2.0 implements automatic console
logon for local password-based accounts; future settings providers can be added independently. It has no runtime
third-party dependencies. Python 3.9+; Windows only for actual settings operations (help works anywhere).

## Install and inspect

From the scripts repo, in the desired Python environment:

```powershell
python -m pip install -e .\modules\windows_manager
windows-manager status --json
wmgr autologin status
wmgr autologin enable -u mcarls -n
```

If upgrading from 0.1.0, rerun the repository bootstrap or reinstall the module
using the command above. Version 0.2.0 fixes editable import resolution when
`scripts/modules` is on `PYTHONPATH`.

`status` reports the registry configuration for **all supported settings**, not all of Windows. The first provider
reports the enable flag, target account, legacy plaintext password presence (not its contents), countdown presence,
forced-logon setting and detected logon banner. `lsa_secret: not inspected` is intentional; the tool never retrieves
the secret. A configured enable flag is not proof that credentials exist, are still valid, or will work at boot.

## Enable / disable automatic logon

Run from an elevated native Windows terminal. Mutations preview by default; use `-a/--apply` to make changes.

```powershell
wmgr autologin enable -u mcarls -a
wmgr autologin status -j
# When unattended operation is no longer needed:
wmgr autologin disable -n
wmgr autologin disable -a
```

Use the actual Windows account password, not a Windows Hello PIN. The password is collected in a non-echoing
interactive prompt, verified once against the local account database and passed in-process to Microsoft's LSA API.
No password arguments, environment-variable inputs, files, output, plaintext registry writes, or secret retrieval.
A mutable native buffer is cleared after use, but Python string memory cannot be guaranteed to be zeroized.

The enable flag is set last. Enable refuses existing enabled configurations, legacy plaintext, unexpected values,
logon counters, forced automatic logon or detected banners. Disable first to change credentials; existing saved
passwords are not backed up or restored. On a failed enable, recovery attempts to disable logon, clear the attempted
secret, and restore previous account fields; inspect status and retry disable if recovery reports errors. Disable
turns off the flag before deleting both encrypted and legacy plaintext credentials. It leaves account-name fields
and unrelated policy values intact. Do not run configuration commands concurrently or alongside another tool.

**Risk:** automatic logon grants physical access to the console desktop; administrators can recover an LSA secret.
Do not enable on shared or physically unsecured machines. This first release only targets local account names.
Microsoft-account, Entra and AD accounts are not qualified. Other policies and Windows Hello restrictions may
prevent automatic logon; the CLI does not change or bypass those policies. It does not guarantee login after an
update, change BIOS settings, configure mining startup, change your account password, or reboot your computer.

### Qualification before relying on unattended recovery

1. In a disposable Windows 11 guest, create a local non-empty-password test user with no production credentials.
2. Inspect status, preview enable/disable, and run enable with a deliberately wrong password once; verify no change.
3. Apply enable with the correct test password; verify status, absence of plaintext, and successful console logon
   after a normal reboot without keyboard input.
4. Disable, reboot, verify normal password prompt and absence of the stored secret using an appropriately
   authorized guest-only verification approach that does not expose secret contents.
5. Test actual mining startup, remote connectivity and BIOS power recovery on the target host separately; keep a
   fallback access plan. Do not assume that a successful registry write establishes reboot readiness.

## Development

```powershell
python -m pytest tests -q
python -m ruff check windows_manager tests
```

Run these from this module directory. Unit tests use fakes and never change real settings.

References: [Microsoft automatic logon guidance](https://learn.microsoft.com/en-us/troubleshoot/windows-server/user-profiles-and-logon/turn-on-automatic-logon),
[Protecting the automatic logon password](https://learn.microsoft.com/en-us/windows/win32/secauthn/protecting-the-automatic-logon-password),
[Sysinternals Autologon](https://learn.microsoft.com/en-us/sysinternals/downloads/autologon).
