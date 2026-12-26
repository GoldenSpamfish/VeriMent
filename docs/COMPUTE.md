# Running bigger simulations

Most work fits in a Claude cloud session or on a laptop. Before a simulation starts, VeriMent says how long it will take and how much memory it needs. If it can't fit, it stops and points here.

## Do I need more?

| Run | Rough size | On a 2-core, 16 GB cloud session |
| :--- | :--- | :--- |
| Stress on one bracket | 30,000 nodes | 30 seconds |
| Stress with fine detail | 90,000 nodes | 4 minutes |
| Stress, the most that fits | about 190,000 nodes | 15 to 20 minutes |
| Airflow, `fast` mesh | up to 450,000 cells | 6 minutes |
| Airflow, `standard` mesh | up to 1.6 million cells | 35 minutes |
| Airflow, `fine` mesh | up to 5 million cells | several hours |

Stress runs grow fast: twice the nodes takes about four times as long. Ask first: `env-compute --nodes 300000` or `env-compute --cells 5000000`.

You need a bigger computer for a whole assembly in one stress run, a fine airflow mesh, or many runs at once, such as a parameter sweep.

## Which way

**Your own workstation.** Free if you have one. It has to be on.

**A rented computer.** Any provider that rents Ubuntu 24.04 by the hour works. For stress, pay for memory: 64 GB or more. For airflow, pay for cores: 16 or more. Turn it off when you're done, because you pay while it runs.

## Set it up once

You need SSH access with a key, not a password.

```bash
env-machines add big --ssh you@address     # any short name
env-machines setup big                     # installs the solvers, about 3 minutes
env-machines compare big                   # the same run here and there should agree
env-machines use big                       # heavy runs go there from now on
```

Or ask Claude: **"Set up you@address as my big computer for simulations."**

- Only the files of each run are sent, and they are deleted there afterwards.
- If that computer can't be reached, the run stops and says so. It never moves somewhere else by itself.
- `env-machines use here` switches back. `VERIMENT_RUN_ON=big` uses it for one run.
- For Windows, install WSL with Ubuntu 24.04 and add `--shell "wsl -d Ubuntu-24.04 -- bash -s"`.

## From a chat in the browser

A cloud session normally can't reach other computers over SSH. Two ways around that:

1. **Run Claude on the bigger computer.** Open your project there in the Claude desktop app or Claude Code. Everything then runs on it.
2. **Split the work.** Do the design in the browser and push it. On a computer that can reach the big one, ask Claude to pull, run the simulation and push the results. The results are part of the project, so the browser session sees them after a pull.
