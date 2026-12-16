# LabDock RT — Phase 1 CI/CD

## Workflows

Pull requests and manual workflow dispatches run two workflows on Ubuntu 24.04. Updates to an open pull request rerun the checks; pushes without an open pull request do not trigger CI. No board, credentials or paid external service is needed. The workflow token has read-only repository access. This is continuous integration and delivery of test artifacts, not automatic deployment.

| Check (GitHub job name) | Scope | Initial policy |
| --- | --- | --- |
| Firmware (physical) | ESP-IDF build, all LEDs, real GPIO/ISR code, standard two-hour loans | Required |
| Firmware (wifi) | ESP-IDF build with physical configuration and dummy Wi-Fi credentials | Required |
| Native tests and coverage | GCC strict warnings, ASan/UBSan, loan manager and protocol assertions, host codec/database/measurement tests, mocked socket and controller tests, gcovr reports | Required |
| Cppcheck | Portable C and tests; advisory inspection of firmware without SDK headers | Required (portable analysis only) |
| C formatting | clang-format 18, Allman braces | Advisory until baseline formatting is committed |

Firmware builds use the official `espressif/idf:v6.1` release tag, selected because the uploaded sdkconfig identifies ESP-IDF 6.1.0. Confirm `idf.py --version` locally. The version tag is not an immutable digest; if tighter reproducibility is needed, pin the verified image digest. Both builds retain the checked-in sdkconfig and physical config.h settings. The Wi-Fi build adds dummy credentials in its disposable checkout. All three wired LEDs are enabled. The physical-mode artifact is not a hardware-verified release: check GPIO wiring, LED settings and configuration before flashing any artifact.

## Run locally

From the repository root, on Linux with GCC:

```sh
bash scripts/test-native.sh
```

This produces results and GCC coverage data in the ignored `build_ci/native/` directory. On macOS, if the Apple compiler does not provide GNU gcov compatibility, build and run a single test directly:

```sh
mkdir -p build/native
cc -std=c11 -Wall -Wextra -Werror -pedantic -Ifirmware/main \
  firmware/main/loan_manager.c tests/test_loan_manager.c -o build/native/test_loan_manager
./build/native/test_loan_manager
```

On Linux with gcovr installed:

```sh
gcovr --root . --filter 'firmware/main/loan_manager\.c$' --print-summary build_ci/native
```

The initial target is 90% line coverage on loan_manager.c; this is a target, not a blocking threshold. Inspect branch coverage as well. Coverage is not the percentage of the entire firmware that is tested. Add tests for uncovered behavior before introducing a threshold.

To inspect formatting on Linux with clang-format-18 installed:

```sh
git ls-files -z -- 'firmware/main/*.c' 'firmware/main/*.h' 'tests/*.c' 'tests/*.h' | xargs -0 -r clang-format-18 --dry-run --Werror
```

The Stage 3 baseline mixes brace styles. To avoid a large unrelated source diff, the initial formatting check is advisory. In a separate reviewed commit, use the same command with `-i` instead of `--dry-run --Werror`, review the diff, run tests, then remove `continue-on-error: true` from the formatting step. Only then make formatting required.

## GitHub setup (repository administrator)

1. Push the CI files and open the Actions tab. Confirm both workflows run and inspect each job's logs.
2. Go to Settings > Branches > Add branch protection rule (or Settings > Rules > Rulesets, if available). Target `main` or your actual default branch.
3. Require a pull request before merging and one approval, and require status checks to pass. Select the observed check names for all three firmware modes, Native tests and coverage, and Cppcheck. Do not select C formatting until it is blocking. Enable up-to-date branches if suitable for your team's workflow.
4. Disable force pushes and deletion. Save. Test with a pull request. Availability of these settings depends on repository permissions and plan.

A Git patch cannot change server-side repository settings. If branch protection is unavailable, use pull requests and require teammates to verify the checks manually.

## Downloading reports

Actions > select the workflow run > Artifacts. Firmware artifacts include application, bootloader and partition binaries, ELF/map, generated flash arguments, SDK configuration and `idf.py size`, `size-components` and `size-files` reports. Inspect `flasher_args.json` for the actual offsets; never guess them. Native test artifacts contain test output and coverage reports (HTML/XML). The Cppcheck artifact contains firmware-analysis messages. Retention is 14 days. Download important reports for the interview.

These checks do not prove physical switch operation, debounce behavior, task scheduling, CPU load, runtime stack/heap usage, or real-time deadlines. Measure those on the actual device separately. No OTA or physical flashing is performed in CI.
