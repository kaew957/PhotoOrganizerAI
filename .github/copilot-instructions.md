# GitHub Copilot Instructions — PhotoOrganizerAI

Follow these project standards on every task (web, mobile, and CLI) to stay aligned with local Antigravity (`Agy`) workflows and CI checks.

## 1. Check Environment & Dependencies Before Editing
- Inspect `requirements.txt` (and `requirements_win64.txt` / `requirements_win32.txt` when touching platform-specific code) before editing code or adding imports.
- Do not introduce new third-party dependencies without updating the appropriate `requirements*.txt` file and verifying compatibility across `windows-latest` (`x64`, `x86`) and `ubuntu-latest`.
- Ensure `pytest` (`pytest<9`) and required dependencies are installed before running tests.

## 2. Verify Every Change With `pytest -q`
- After making code changes, run `pytest -q` and ensure all tests pass before committing or finalizing a pull request.
- Always verify cross-platform fallback behavior (`tests/test_platform_fallback.py`) when touching OS/architecture detection or startup code.
- If modifying files under `android-app/`, verify the Android build/tests as well (`./gradlew testDebugUnitTest && ./gradlew assembleDebug` if Gradle is present, or `bash android-app/build_apk.sh` for the Android SDK CLI pipeline).
- Never commit or push broken or failing tests.

## 3. Cross-Platform Credential & Security Rules (Windows, Linux, Android)
- **Never commit or expose secrets**: Do not hardcode, log, print, or commit API keys, OAuth tokens, passwords, private certificates, `.env` files, or local machine files (such as `GEMINI.md` or local `cache.db`).
- **Use platform-appropriate secure storage**:
  - **Windows**: Protect sensitive credentials using Windows DPAPI (`CryptProtectData` / `CryptUnprotectData`) and never fall back to world-readable plaintext files.
  - **Linux / macOS**: Enforce restrictive file permissions (`0o600` for secret files, `0o700` for secret directories) and avoid leaking credentials via process arguments or logs.
  - **Android**: Use Android Keystore / `SecurityHelper.java` for sensitive data.
- **Preserve security hardening**: Keep all protections in `core/security.py` and `android-app/src/com/kaew957/photoorganizerai/SecurityHelper.java` intact, including:
  - Strict HTTPS / TLS validation (`build_strict_ssl_context`, `secure_urlopen`) and host allowlists
  - Path traversal protection (`safe_join_within`, `sanitize_filename`)
  - Magic-byte file validation and size limits
  - Security HTTP headers / CSP (`SECURITY_HTTP_HEADERS`) and SHA-256 verification
  - Secret redaction in logs and error reports (`redact_secrets`)

## 4. Clean Commits & CI Compatibility
- Stage only task-relevant files and write clear, concise commit messages.
- Keep all jobs in `.github/workflows/ci.yml` (`test` across Windows x64/x86 & Ubuntu, and `android-test` on Ubuntu with JDK 17 + Android SDK) green.
