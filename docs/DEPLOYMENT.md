# Deployment

See the [runtime map](ARCHITECTURE.md) for authority and source selection. Private data Actions run at 00:17 UTC from the 2026-12-19 plan date. Inspect actual run conclusions and the persistent production receipt. An enabled schedule does not prove collection completed.

The public [Pages workflow](../.github/workflows/pages.yml) runs separately at 00:47, 01:47 and 02:47 UTC or by authorized dispatch. It uses a read-only data checkout, the commit that last changed the pointer, and the selected frontend revision. Compare the data revision, SQLite digest, version, source revision and browser digest before staging. Only reviewed export JSON and web files belong in Pages. Confirm deployment and HTTPS manifest readback separately.

On failure, distinguish collection, snapshot, export, transport, build, upload, deployment and readback. Check the existing artifact before expiry. Preserve the last verified deployment. See [recovery](RECOVERY.md). Never rerun collection to fix a transport failure alone.

[Initial deployment record](DEPLOYMENT_STATUS_20261029.md) and [October runbook](OCT31_RELEASE_RUNBOOK.md) are historical evidence. Their bootstrap settings do not describe current activation.
