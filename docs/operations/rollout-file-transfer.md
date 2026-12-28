# Browser file-transfer rollout

This Slice 1 rollout covers browser FTP/SFTP browse, upload and download only. CLI file commands and the
VS Code/Cortex-Debug workflow remain out of scope.

## Prerequisites

1. Upgrade the Hub and run migration `20261228_02`.
2. Mount one persistent, owner-only `FILE_TRANSFER_DIR` at the same path for every Hub worker. The
   Docker deployment uses the `file_transfers` named volume at `/data/file-transfers`.
3. Confirm global, per-user and per-Agent byte/active quotas fit available storage.
4. Upgrade Agents before enabling capabilities. Paramiko/cryptography remain installer-managed.
5. Configure FTP passive data ports explicitly and make them reachable from the Agent. Configure SFTP
   with a root and a verified `SHA256:<base64>` host key.

## Canary

1. Publish one SFTP or FTP resource and map it to one target.
2. Reserve the target, open the file capability and connect with one-time credentials.
3. List a directory, upload a synthetic checksum-known file, and download it once.
4. Verify duplicate download claims fail, the spool directory is removed after upload completion or
   one-time delivery, and no credential or file bytes appear in operation/audit/log records.
5. Expire or close the session and verify Agent channels plus quota usage are released.
6. Restart one Hub worker, then another worker must resolve the same pending/ready transfer from the
   shared volume and database state.

## Rollout and rollback

Enable one rig at a time by publishing the matching capability. Disable first by removing that
capability/resource mapping, then close active transfer sessions. Existing raw `tunnel`, serial,
terminal and deploy behavior is unchanged; legacy `network`/`jlink` identifiers remain accepted.

Rollback by restoring the matching database backup and spool volume with the previous Hub/Agent
version. If keeping the additive schema, disable FTP/SFTP capabilities, cancel sessions and run the
normal scheduler reconciliation to sweep spool data. Never replay a queued credential envelope from an
older Agent operation.

## Hardware qualification

Automated tests cover protocol bounds, traversal/symlinks, owner/claim races, recovery and quotas.
Qualification against a physical FTP appliance, physical SFTP server, real passive NAT/firewall ranges,
and both Linux/Windows Agent hosts remains a release/manual gate.
