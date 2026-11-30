# Releasing

Releases are tag-driven. A push of `vX.Y.Z` runs the complete reusable CI workflow, checks that all
version sources and the changelog agree with the tag, and only then publishes the image and release assets.
Publishing is intentionally unavailable through manual workflow dispatch, and the release workflow does
not maintain a mutable `latest` image alias. Consumers should pin `:X.Y.Z`.

## Before tagging

1. Update `backend/pyproject.toml`, `sdk/python/pyproject.toml`, the frontend and VS Code package metadata,
   `backend/app/core/config.py`, and the agent version together.
2. Regenerate lockfile metadata if any package version changed.
3. Add a `## vX.Y.Z` changelog section with upgrade, rollback, and manual verification notes.
4. Run the version check and focused production checks:

   ```bash
   python3 scripts/check-release-version.py X.Y.Z
   backend/.venv/bin/pytest -q backend/tests/test_server_installers.py backend/tests/test_backup_restore.py
   docker compose config --quiet
   POSTGRES_PASSWORD=test SECRET_KEY=test TARGETHUB_DOMAIN=hub.example.invalid \
     docker compose -f docker-compose.yml -f docker-compose.tls.yml config --quiet
   ```

5. Complete the [manual verification checklist](../MANUAL_VERIFICATION_CHECKLIST.md), especially a
   PostgreSQL restore drill and public TLS certificate issuance.

## Publish

Push the annotated version tag only after the target commit is on the protected release branch and its CI
run is green:

```bash
git tag -a vX.Y.Z -m "TargetHub vX.Y.Z"
git push origin vX.Y.Z
```

The release workflow requires reusable CI, verifies version consistency, builds linux/amd64 and
linux/arm64 images, and attaches the SDK wheel, VS Code extension, agent files, and `SHA256SUMS`. If
verification fails, do not move the tag. Correct the release commit and create a new version.
