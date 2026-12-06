---
status: accepted
---

# Use Standalone Release Bundles for Linux Persistent Deployments

[简体中文](0026-install-released-bundles-for-linux-servers.md) · [Documentation index](../README.en.md) · [Glossary](../../GLOSSARY.en.md) · [Linux deployment](../web.en.md#systemd-service) · [Developer guide](../development.en.md)

Earlier Linux deployment examples launched from a Git checkout and required syncing development dependencies on every update. Standalone release bundles already include the Python runtime, so both everyday use and server deployments now target released bundles uniformly. Both READMEs expose release bundles and install channels, while source-launch steps live in the developer guide.

The Linux persistent deployment guide reuses the existing one-line install script, followed by the operator explicitly registering a `systemd` service. The service runs the installed binary as the same regular Linux user who installed and configured it, ensuring foreground verification, autostart on boot, and subsequent updates all share that user's data directory. Users who only need foreground runs simply install and run the binary; system services are registered and managed by operators with privileges.

When switching an existing source deployment to a release bundle, stop the service and back up data first. Compatible data continues working in the same user's data directory; legacy deployments that stored data inside a project-local portable directory follow the migration steps in the deployment guide.
