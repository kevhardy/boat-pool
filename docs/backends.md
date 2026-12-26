# Backends

A backend is a program that creates, reaches and deletes sandboxes. boat-pool does the rest: jobs, checkouts, T3 links, patches, pausing and safety checks. The default backend is the `boat` CLI. [`boat-pool-proxmox`](proxmox.md) is a second one, in a single Python file.

To use Incus, a cloud provider or anything else, write a program that answers the commands below and pass its name to `init`.

```sh
boat-pool init --backend my-backend --template TEMPLATE --environment ENVIRONMENT
```

## Calls

boat-pool runs `PROGRAM --json --no-update COMMAND`. Print one JSON object on stdout and exit with 0.

| Command | Must do | Must print |
| --- | --- | --- |
| `env list` | list the named worker settings | `environments[]` with `name`, `selectedRepositories: []`, `effective.passSecrets: false`, `effective.passSandboxCredentials: false` |
| `limits --all` | say whether workers can start | `canStart`, `subscriptionRemainingSeconds` (a large number if time is free) |
| `fork TEMPLATE --environment NAME --ttl S --no-monitoring --label K=V...` | copy the template, store the labels with the copy, start it | `id` |
| `list --label K=V...` | find sandboxes that have all of the labels | `sandboxes[]` with `id`, `state`, `labels` |
| `info ID` | describe one sandbox | `sandbox` with `id`, `state`, `labels`, and `archiveAfter` if it stops by itself |
| `resume ID --ttl S --no-wait` | start a stopped sandbox with its files | any object |
| `stop ID` | stop it and keep its files | any object |
| `extend ID --ttl S` | move `archiveAfter` | any object |
| `delete --yes ID` | delete it | any object |
| `exec --timeout S ID COMMAND` | run a shell command as the worker user | `exitCode`, `stdout`, `stderr`, `timedOut`; exit with the same code |
| `exec --detach ID COMMAND` | start a command that outlives the call | any object |
| `files put ID LOCAL REMOTE` | copy a file (only for `--tailscale`) | any object |
| `forward ID --bind 127.0.0.1 --local PORT --remote PORT` | forward a local port until it is stopped | nothing |

- `state` is `ready` once `exec` works, `stopped` when it is off, and `starting` in between.
- Set the labels in the same step that creates the sandbox. boat-pool finds a sandbox by its labels when a reply is lost, and never deletes one without them.
- `info TEMPLATE` also needs `stoppedAt`, `snapshotVerifiedAt` and `stop.status: "completed"`. If templates never expire, use the current time.
- `forward` must stay in the foreground and keep its own command line, because boat-pool finds it by that.

On failure, print `{"event": "error", "error": "MESSAGE", "status": null}` and exit with 1. Use `"status": 404` only when the sandbox is certainly gone: boat-pool then closes the job without deleting anything.

## The template

Workers need Linux, Git, Bash, Python 3.11 or newer, and T3 Code at `~/.local/bin/t3`. The template must not contain T3 state.
