# pulsar role (Pulsar BYOC on BiBiGrid)

Turns a SimpleVM BiBiGrid cluster into a [Pulsar](https://pulsar.readthedocs.io) endpoint that a Galaxy server can
send jobs to ("bring your own compute"). Galaxy and Pulsar talk over RabbitMQ; Pulsar runs each job on the cluster's
Slurm workers.

## When it runs

The client adds this role to BiBiGrid's `userRoles` when the backend passes `is_pulsar=True` to `start_cluster`
(`simple_vm_client/bibigrid_connector/bibigrid_connector.py`, `_extend_with_pulsar_roles`). It runs once for the master and
once for the workers, with these variables:

| Variable | Value |
|---|---|
| `pulsar_scheduler` | `slurm` |
| `pulsar_connection` | `mq` |
| `pulsar_message_queue_url` | generated per cluster: user `<cluster name>-pulsar`, random password, vhost `/pulsar/<user>` |

## What it sets up

**Master** (Pulsar host):

- Pulsar (`pulsar_package_version`, 0.16.6) in `/opt/pulsar/venv`, config in `/opt/pulsar/config`, as the systemd
  service `pulsar`. It runs as the cluster user `ubuntu`, not root.
- Pulsar's job data on BiBiGrid's NFS share, so every worker sees it: `/vol/spool/pulsar/staging`, `deps` and
  `persisted_data`. The role does not mount anything; it stops if `/vol/spool` is missing.
- Jobs go to Slurm with `sbatch` (manager `queued_cli`). Each job's cores and memory come from Galaxy's
  `submit_native_specification`. DRMAA is not used: the packaged slurm-drmaa does not match BiBiGrid's Slurm.
- `/opt/pulsar/byoc-connection.yml` (no secrets) and `/opt/pulsar/byoc-secrets.yml` (RabbitMQ user and password).
  The PULSAR BYOC information page (resenv) shows them to the user for the Galaxy BYOC form.

**Workers:** the Galaxy CVMFS repositories (reference data, containers) and Apptainer. The role checks that
`data.galaxyproject.org` and `singularity.galaxyproject.org` mount and fails the worker otherwise.

## Status and watchdog

`byoc-connection.yml` carries Pulsar's state, which the information page shows:

| `pulsar_service` | Page | Meaning |
|---|---|---|
| `running` | OPERATIONAL | Pulsar runs, its queue consumers are alive and it reached RabbitMQ |
| `waiting_for_mq` | WAITING | RabbitMQ refuses the login or the vhost: the account is not active yet |
| `failed` | FAILED | Pulsar does not run, cannot reach RabbitMQ, or its queue consumers stopped for another reason |

`pulsar_service_message` holds the details for `waiting_for_mq` and `failed` (log lines, password masked); the page
explains the states itself. `pulsar_service_checked` is when the state was last checked (UTC).

**Why a watchdog.** A new cluster usually starts before its RabbitMQ account exists: Galaxy's admins create it only
after the user submits the BYOC form. Pulsar's queue consumers then stop on the refused login while the process keeps
running, and Pulsar does not reconnect when the account appears later; only a restart helps.

- **During the build** the role checks that Pulsar stays up for about 30 seconds, then asks the watchdog about the
  current run. Nothing here fails the build (BiBiGrid would delete the cluster).
- **Afterwards** the systemd timer `pulsar-watchdog.timer` runs `/usr/local/sbin/pulsar-watchdog`
  (`files/pulsar_watchdog.py`) every `pulsar_watchdog_interval`. It reads the log of Pulsar's current run only. If the
  consumers stopped, it restarts Pulsar, but only a run at least `pulsar_watchdog_restart_after` seconds old; once a
  restart logs in, that run's log is clean and nothing is restarted again. If RabbitMQ cannot be reached at all, Pulsar retries by itself, so the watchdog only reports it. A stopped
  service is reported, not restarted, and a service that systemd is restarting is left for the next run. Each run
  rewrites the `pulsar_service` lines.
- **How fresh the page is.** The page reads the file on every request, so the status is at most one minute old. It
  shows when it was last checked, and reloads itself every 30 seconds while the state is not OPERATIONAL, so a user
  waiting for the account sees it switch without reloading. It does not query Pulsar itself.
- Pulsar logs at INFO (`pulsar_log_level`), not the upstream DEBUG, so journald's rate limit does not drop the lines
  the watchdog looks for.

The watchdog is a script in this role, not a package: it needs only `python3` (standard library), `systemctl` and
`journalctl`.

## Main settings (`defaults/main.yml`)

| Variable | Default | Meaning |
|---|---|---|
| `pulsar_package_version` | `0.16.6` | Pulsar version; 0.16.6 or newer passes Galaxy's resources to `sbatch` |
| `pulsar_user_name` | `ubuntu` | user Pulsar and its jobs run as |
| `pulsar_shared_dir` | `/vol/spool` | BiBiGrid's NFS share; Pulsar uses `<shared_dir>/pulsar` |
| `pulsar_cvmfs` | `true` | mount the Galaxy CVMFS repositories on the workers |
| `pulsar_service_check_interval` | `3` | seconds between the 10 checks during the build |
| `pulsar_watchdog_interval` | `1min` | how often the watchdog checks Pulsar and updates the status |
| `pulsar_watchdog_restart_after` | `300` | seconds a Pulsar run must be old before the watchdog restarts it |

The role wraps `galaxyproject.pulsar`, `galaxyproject.cvmfs` and `usegalaxy_eu.apptainer` (`requirements.yml`). Their
own defaults win over this role's defaults, so `tasks/endpoint.yml` and `tasks/workers.yml` pass the values that must
reach them as facts. Add a variable there when you override one of theirs.

## Checking a cluster

On the master:

```bash
systemctl status pulsar                      # active, User=ubuntu
journalctl -u pulsar -n 50                   # connection errors, crashes
grep -E 'staging|manager' -A1 /opt/pulsar/config/app.yml
cat /opt/pulsar/byoc-connection.yml          # pulsar_service: running
systemctl list-timers pulsar-watchdog.timer  # next watchdog run
journalctl -u pulsar-watchdog -n 20          # watchdog runs
pulsar-watchdog --report                     # the state now, changes nothing
```

After a job from Galaxy: `sacct -j <job id> -o User,AllocCPUS,ReqMem,State` shows `ubuntu` and the requested
resources. On a worker: `ls /cvmfs/singularity.galaxyproject.org`.

## Limits

- The `ubuntu` user has passwordless sudo, so a job could become root on the cluster. The cluster belongs to the user
  who brings it, so this was accepted instead of a second user with the same uid on every node.
- Running a newer version of the role on a master set up by an older one (Pulsar as root) fails on the root-owned
  venv; run `chown -R ubuntu:ubuntu /opt/pulsar` first, or rebuild the cluster.
- The RabbitMQ host is fixed in `bibigrid_connector.py` (`mq.galaxyproject.eu`).
