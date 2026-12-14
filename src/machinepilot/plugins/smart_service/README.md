# SmartService

Manage explicitly registered systemd user units or deployed rootless Compose containers identified by exact labels. Recovery requires service_restart, cooldown, and hourly budgets, with identity/state checks before execution and health checks afterward. HTTP/TCP checks additionally need network; log contents need read_content.

Compose requires compose_file, compose_project, service, and docker_host. The socket must belong to the current user under `/run/user/UID`, and the daemon must establish rootless operation. A narrow host interface starts/stops/restarts only existing container IDs matching exact labels. It never exposes sockets, runs up/build/exec, or creates unknown services. Inspect `mach plugin schema smart-service`; missing dependencies and unknown state block execution. Cancellation cannot promise to undo submitted actions.
