<!-- Managed by Codela (usecodela.com). Edits here are replaced on the next update; remove a lesson from the Codela dashboard instead. -->

# Kalshi request signing must support both Ed25519 and RSA-PSS keys [high]

Kalshi keys can be Ed25519 (dashboard default) or RSA. Sign timestamp+METHOD+path (no query) with Ed25519 directly, or with RSA-PSS SHA-256.

## What went wrong
The request signer assumed every Kalshi private key was RSA. Its docstring said it signed with "RSA PSS signing method" over timestamp + method + path, with no handling for other key types and no stripping of the query string. Kalshi's dashboard issues Ed25519 keys by default and also issues RSA keys. It picks the verification method from the registered public key. Ed25519 must sign the pre-sign message bytes directly. RSA must use PSS with SHA-256, MGF1-SHA256 and a digest-length salt. The fix added a signer that branches on the loaded key type and raises a clear error for unsupported types. It signs only the path with the query string removed. The account test now shows the error text, without the private key.

## Why it matters
An account whose key is Ed25519, the default Kalshi hands out, cannot sign requests correctly if the signer only knows RSA. Users add a key on the Accounts page, the bot cannot authenticate with Kalshi, and that account does not trade. Including the query string in the signed path is another way to produce signatures that do not match the documented pre-sign text.

## Evidence
- Commit message: "Kalshi verifies Ed25519 over the pre-sign text and RSA with PSS SHA-256."
- The old _sign_request docstring said "Sign request using RSA PSS signing method as per Kalshi API docs" and built message = timestamp + method.upper() + path.
- The new sign_kalshi_message branches on ed25519.Ed25519PrivateKey (sign(message)) and RSAPrivateKey (PSS with MGF1(SHA256), salt_length=DIGEST_LENGTH, SHA256). For any other type it raises KalshiAPIError "Kalshi accepts RSA and Ed25519."
- The new _sign_request uses path.split("?", 1)[0] before signing. Its docstring says "The path must not include the query string."
- README: "Kalshi issues both Ed25519 (the default in the dashboard) and RSA keys; the signer uses Ed25519 or RSA-PSS with SHA-256 to match the key."

## Applies when
- Editing kalshi_client signing, private key loading, or the KALSHI-ACCESS-* auth headers
- Adding a new code path that calls the Kalshi API with a stored or environment private key
- Changing how dashboard-stored PEM keys are loaded or validated

## Does not apply when
- Calls to SofaScore, ESPN or other services that do not use Kalshi key signing
- Dashboard login and CSRF handling, which do not involve Kalshi keys

## Ways to fix
- Decide the signing algorithm from the loaded private key type, never from a fixed assumption. Ed25519 signs the raw message. RSA uses PSS with SHA-256, MGF1-SHA256 and a digest-length salt.
- Build the signed message as timestamp + uppercase method + path, with any query string removed.
- Raise a clear error for unsupported key types instead of failing obscurely. Surface the error text in the account test result without exposing the private key.
- When testing signing changes, cover both an Ed25519 key and an RSA key.

## Check before you finish
Answer from your diff; if the answer is no, fix it first: Does the signer branch on the loaded private key type, using Ed25519 for Ed25519 keys and RSA-PSS SHA-256 for RSA keys, rather than assuming RSA?
