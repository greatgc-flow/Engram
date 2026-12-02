# Owner signing ceremony

1. On the owner's signing machine, use a trusted OpenSSL 3.x on `PATH` and generate two passphrase-encrypted Ed25519 keys outside the checkout. OpenSSL prompts for each passphrase and again when it exports the public key.

   ```powershell
   python tools/release/pack_catalog.py keygen --out E:/engram-keys --key-id pack-primary-2026
   python tools/release/pack_catalog.py keygen --out E:/engram-keys --key-id pack-standby-2026
   ```

   Keys may be kept on offline media with passphrases stored separately. The custody decision on 2026-12-02 also allows the lead to keep each encrypted PKCS#8 `.key.pem` and its random passphrase in a `<key-id>.pass.dpapi` file on the lead's Windows PC. Use a per-user folder outside all checkouts with an ACL restricted to the lead's Windows account. Store the passphrase with `ConvertFrom-SecureString` without a separate encryption key so Windows DPAPI protects it for the current user.

   Keep an offline backup of both encrypted keys and their passphrases. Store the backup passphrases separately in a form recoverable without access to the lead's Windows account. Keep the standby key for rotation. Only the public PEM enters the checkout. Production keys and passphrases stay off CI.

   Standby `pack-standby-2026` public PEM SHA-256 (exact file bytes) is `5f550ff9d8aca892c9131474ec1a606929d37d13169330f972586b9718e10d2a`.

2. Review the verifier artifact from `pack-verifier.yml`, including its SHA-256, DLL imports and OpenSSL redistribution terms. Place the reviewed executable at `_sys/core/pack-verifier/openssl.exe` and its license at `_sys/core/licenses/OpenSSL-LICENSE.txt`. Prepare `_sys/defaults/packages/update-trust.json` with the active `key_id`, its public PEM, the verifier SHA-256, `verifier_dependencies: {}`, and the approved publishers, `valid_until` and `minimum_sequence`. Use the [shipped policy contract](E4_SIGNED_FIXTURE.md#shipped-catalog-preflight) for the remaining fields. The build fills `catalog_sha256`.

3. Review the release archives and exact manifest bytes. Create a draft with `sequence`, UTC `expires_at` in `YYYY-MM-DDTHH:MM:SSZ` format, and `releases`. Each release row has `package_id`, `profile`, `publisher_key_id` and the lowercase `manifest_sha256` of the input JSON file. Supply the current manifest files in a flat directory. Any trusted historical manifests must already be in the checkout or in that directory. Keep the previous catalog in the checkout as the sequence baseline and choose a higher sequence even when rotating keys. Set expiry at or before `valid_until`.

   ```powershell
   python tools/release/pack_catalog.py build --draft E:/reviewed/draft.json --manifests E:/reviewed/manifests --root .
   ```

4. Review the generated catalog and trust digest. Sign with the active key. OpenSSL reads the passphrase from the console by default. Use `--passin-env NAME` with a variable name matching `^ENGRAM_PACK_[A-Z0-9_]+$`. The OpenSSL child process inherits the variable, and the caller removes it afterwards. Signing succeeds only when the shipped verifier accepts the exact catalog and detached signature against the shipped trust policy. `sign --openssl PATH` selects an alternate local signing executable.

   ```powershell
   python tools/release/pack_catalog.py sign --key E:/engram-keys/pack-primary-2026.key.pem --root .
   ```

   For DPAPI custody, run as the Windows user who encrypted the passphrase and set `$keyDir` to the per-user key folder.

   ```powershell
   $keyDir = Join-Path $env:LOCALAPPDATA 'EngramSigning'
   $keyId = 'pack-primary-2026'
   try {
       $passphrase = Get-Content -LiteralPath (Join-Path $keyDir "$keyId.pass.dpapi") -ErrorAction Stop |
           ConvertTo-SecureString -ErrorAction Stop
       $env:ENGRAM_PACK_SIGN_PASSPHRASE = [System.Net.NetworkCredential]::new('', $passphrase).Password
       python tools/release/pack_catalog.py sign --key (Join-Path $keyDir "$keyId.key.pem") --root . --passin-env ENGRAM_PACK_SIGN_PASSPHRASE
   } finally {
       Remove-Item Env:ENGRAM_PACK_SIGN_PASSPHRASE -ErrorAction SilentlyContinue
   }
   ```

5. Return the verified catalog, trust policy, detached signature, approved manifests and reviewed verifier to the lead. The lead reviews and commits those release inputs. Publish the core release and the separate ContentFlow pack archive assets after approval.

6. To rotate, replace the trust policy's active key ID and public PEM with the standby pair. Set the new validity window, increment the catalog sequence from the last shipped value, and repeat build, signing and verification. Generate and back up a new standby key. If the active key is compromised, stop signing and publishing with it, review affected releases, and issue a corrected core release through the core release channel with replacement trust and a higher catalog sequence. Notify users to update core so their installation receives the replacement trust.
