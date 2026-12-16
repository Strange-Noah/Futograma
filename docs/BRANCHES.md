# Branch management

Each development branch owns a feature or a review until integration. Reuse it for successive batches. Keep production changes under the separate main approval process. Historical construction runs only from a code SHA with its own passing CI and the designated private handoff ref.

Store evidence with the existing private release and report mechanism. Use a unique run ID under the corresponding reports directory. Keep the SHA, tree, parent, manifest, checksums, accepted snapshots and resume instructions. Avoid a new branch for each acceptance, replay or retry.

A retirement index is a tag in the original repository containing branches.json. Its parents retain the archived objects and carry no deployable code. Compare the recovered object IDs with git merge-base --is-ancestor and the remote index, then verify the asset metadata and content. After explicit approval and a last check of current dependencies, use an atomic deletion guarded against moved tips. To restore, resolve the original full SHA from the index, confirm the branch name is free and recreate the exact reference at that object. Re-read the restored commit and asset hashes. Never point production at the index.

When an exact ancestry check fails, review the patch separately. Keep unique work until the appropriate regression has passed and the integration is approved. Names used for rollback, authority, active Actions and external consumers remain reserved.

The historical continuation adapts the dated dossier policy and tests from commit 8473176dfcff80c6176b58192f974f01712a8849 as an independent review. The comparison does not replace authoritative classification or approve historical membership by itself.
