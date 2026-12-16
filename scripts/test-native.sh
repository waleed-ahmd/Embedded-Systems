#!/usr/bin/env bash
set -euo pipefail
cd "$(dirname "$0")/.."
mkdir -p build_ci/native
# Native tests deliberately exclude hardware/FreeRTOS dependencies.
flags=(-std=c11 -Wall -Wextra -Werror -g -O0 -I firmware/main)
sanitize=(-fsanitize=address,undefined -fno-sanitize-recover=all -fno-omit-frame-pointer)
cc "${flags[@]}" "${sanitize[@]}" \
  firmware/main/loan_manager.c tests/test_loan_manager.c -o build_ci/native/test-sanitized
build_ci/native/test-sanitized | tee build_ci/native/test-results.txt
cc "${flags[@]}" "${sanitize[@]}" \
  firmware/main/proto.c firmware/main/loan_manager.c tests/test_proto.c -o build_ci/native/test-proto
build_ci/native/test-proto | tee -a build_ci/native/test-results.txt
cc "${flags[@]}" "${sanitize[@]}" \
  firmware/main/event_buffer.c tests/test_event_buffer.c -o build_ci/native/test-events
build_ci/native/test-events | tee -a build_ci/native/test-results.txt
cc "${flags[@]}" "${sanitize[@]}" \
  firmware/main/loan_manager.c firmware/main/proto.c tests/test_recovery.c -o build_ci/native/test-recovery
build_ci/native/test-recovery
python3 tests/test_controller.py
python3 tests/test_communication.py
python3 tests/test_diagnostics.py
python3 tests/test_wifi_transport.py
python3 host/test_codec.py
python3 host/test_measure.py
python3 host/test_database.py
python3 host/test_recovery.py
# Separate executable for coverage: no mixing sanitizer and coverage data.
rm -f build_ci/native/*.gcda build_ci/native/*.gcno
cc "${flags[@]}" --coverage -c firmware/main/loan_manager.c -o build_ci/native/loan_manager.o
cc "${flags[@]}" --coverage -c tests/test_loan_manager.c -o build_ci/native/test_loan_manager.o
cc --coverage build_ci/native/loan_manager.o build_ci/native/test_loan_manager.o -o build_ci/native/test-coverage
build_ci/native/test-coverage
