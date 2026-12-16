# Stage 9 — release and submission checklist

Based on the supplied CS4447 2026–27 draft specification (pp. 2–5).
The stated interview is 17 December 2026; confirm actual slot and submission
deadline on Brightspace (the draft does not specify the submission deadline).
Only one submission per team. Include a GitHub link accessible to the lecturer.

## Requirements traceability

| Spec requirement | Implementation | Evidence to verify before submission |
| --- | --- | --- |
| 1. Three prioritised tasks | Sensor 8, controller 6, communication 4; load 2 | Task/core design, build, DIAG figures |
| 2. Short ISR/deferred task | GPIO interrupt + task notification | Physical deployment, code walkthrough |
| 3. Inter-task queues, bidirectional | Sensor/command/ACK/status/event queues | Source and demo |
| 4. Local real-time control | Monotonic timer, debounced inputs, controller/LEDs | Real switch and overdue measurements under load/disconnect |
| 5. Sensor or actuator | Four GPIO switches, LED outputs | Real wiring and operation |
| 6. External interface | USB serial / optional Wi-Fi TCP, Python dashboard | Commands, status, disconnect and replay demo |
| 7. Timing evidence | GPIO23, DIAG, Stage 8 runner | Genuine raw results and interpreted graph |
| Stretch: dual core | RT tasks Core 1; comm/Wi-Fi Core 0 | Explain affinities and measured conditions |

Native tests and CI builds provide software/build evidence, not physical
timing results. None of the pending hardware acceptance checks are marked
complete here.

## Before the interview

- [ ] Apply Stage 8 and Stage 9 to the final branch and review diff with team.
- [ ] Run native tests and inspect physical USB and Wi-Fi CI builds.
- [ ] Verify actual firmware configuration and board wiring (HARDWARE.md).
- [ ] Build/flash exact demo commit; test all bays and LEDs.
- [ ] Demonstrate checkout/return and overdue, invalid movement, reconnect.
- [ ] Verify database-backed restart recovery with active and expired loans; preserve due times.
- [ ] Collect Stage 8 raw CSVs and summary graphs with actual conditions.
- [ ] Save idf.py size/size-components, actual `vTaskGetRunTimeStats()` output
      (`runtime cpu-runtime.txt` in the agent) and `diag` free-stack figures.
      Verify the communication stack headroom after requesting the runtime table.
- [ ] Fill presentation with real results; use resource slide in DEMO.md.
- [ ] Rehearse 15 minutes; each team member can explain any module.
- [ ] Confirm submission deadline and lecturer access to GitHub.

## Package two separate source ZIPs

The spec asks for embedded and host source ZIPs, not an entire working tree.
After reviewing and committing the final source, run from the repo root:

```sh
python3 scripts/package-submission.py --out submission/final
```

This uses a clean Git commit, not files lying around in the workspace.
Archives share the `LabDock-RT/` root and can be extracted together to
reproduce the project. Outputs:
- LabDock-RT-embedded.zip (ESP-IDF source/config, tests and helper scripts)
- LabDock-RT-host.zip (Python dashboard, CLI, measurement tool and tests)
- manifest.json (commit, archive hashes and file counts)

The packager uses an explicit source allowlist. It does NOT include .git,
build artifacts, databases, measurements/, credentials or local secrets.h.
If new source modules are introduced, update the allowlist. Check the actual
source and sdkconfig for accidentally hardcoded secrets before committing;
an allowlist is not a secret scanner. Never include a real Wi-Fi password,
private loan data or compiled firmware containing credentials. The example
secrets header contains dummy values. Keep the example's instructions.

Inspect both ZIPs; extract them into an empty folder and test the merged
source tree. Do not overwrite or replace the submitted revision just before
the interview without rerunning acceptance checks.

## Final deliverables

- [ ] Embedded source ZIP.
- [ ] Host source ZIP.
- [ ] Short slide presentation (architecture, priorities, ISR, protocol,
      genuine timing evidence, one-slide resource summary).
- [ ] GitHub repository accessible to lecturer.
- [ ] Retain raw measurements and CI reports separately; include in submission
      if requested and/or link to reviewed evidence in the repo.
- [ ] One team member submits on behalf of everyone.

Keep raw evidence and slides separately until hardware tests are done. The
archives and deck are not final deliverables until their actual contents
have been inspected and the results verified.
