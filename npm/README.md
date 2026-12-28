# npm Distribution Workspace

The workspace contains `packages/launcher`, `packages/runtime-win32` and
`packages/runtime-darwin`. Published names come from each package manifest.

The package contains an `applications` runtime mirror. The `mind` command locates the bundled executable there, then starts it from the caller's current working directory.

Release and publishing procedures are documented in [`PUBLISHING.md`](PUBLISHING.md).
