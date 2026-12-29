# Project Aurora — Reproducible Build, Test & Benchmark Makefile
# Requires: arthac 0.2.0 (e329766), clang, mold (or lld), pkg-config, libllhttp 9.3.x, python3 >= 3.10.

ARTHAC ?= $(shell command -v arthac 2>/dev/null || echo $(HOME)/.local/bin/arthac)
CC := clang
LINKER := $(shell if command -v mold >/dev/null 2>&1; then echo "-fuse-ld=mold"; elif command -v lld >/dev/null 2>&1; then echo "-fuse-ld=lld"; fi)
PYTHON ?= python3

LLHTTP_CFLAGS := $(shell pkg-config --cflags libllhttp 2>/dev/null)
LLHTTP_LIBS := $(shell pkg-config --libs libllhttp 2>/dev/null)

PROFILE ?= dev
ifeq ($(PROFILE),release)
	ARTHA_OPT := --opt=o3
	CFLAGS := -O2 -Wall -Wextra -Werror -Wpedantic -Wconversion -Wshadow -std=c11 -D_GNU_SOURCE -fstack-protector-strong -fPIE $(LLHTTP_CFLAGS)
	LDFLAGS := $(LINKER) -pie -Wl,-z,relro,-z,now $(LLHTTP_LIBS)
else
	ARTHA_OPT := --opt=dev
	CFLAGS := -O1 -g -Wall -Wextra -Werror -Wpedantic -Wconversion -Wshadow -std=c11 -D_GNU_SOURCE -fstack-protector-strong $(LLHTTP_CFLAGS)
	LDFLAGS := $(LINKER) $(LLHTTP_LIBS)
endif

SAN_FLAGS := -fsanitize=address,undefined -fno-omit-frame-pointer
BUILD_DIR := build/$(PROFILE)
SAN_DIR := build/san

NATIVE_SRCS := native/aurora_sys.c native/aurora_net.c native/aurora_http.c native/aurora_shield.c
NATIVE_OBJS := $(BUILD_DIR)/aurora_sys.o $(BUILD_DIR)/aurora_net.o $(BUILD_DIR)/aurora_http.o $(BUILD_DIR)/aurora_shield.o
NATIVE_SAN_OBJS := $(SAN_DIR)/aurora_sys.o $(SAN_DIR)/aurora_net.o $(SAN_DIR)/aurora_http.o $(SAN_DIR)/aurora_shield.o

.PHONY: all check-deps build-native build-native-san test-native test-unit test-unit-o3 test-unit-san test-replay test-phase2 test-bugreport test-replay-send test-native-replay examples test-integration test bench ci clean

all: check-deps build-native examples

check-deps:
	ARTHAC="$(ARTHAC)" $(PYTHON) scripts/check_deps.py

$(BUILD_DIR)/%.o: native/%.c native/%.h
	@mkdir -p $(BUILD_DIR)
	$(CC) $(CFLAGS) -c $< -o $@

$(SAN_DIR)/%.o: native/%.c native/%.h
	@mkdir -p $(SAN_DIR)
	$(CC) -O1 -g -Wall -Wextra -Werror -Wpedantic -Wconversion -Wshadow -std=c11 -D_GNU_SOURCE $(SAN_FLAGS) $(LLHTTP_CFLAGS) -c $< -o $@

build-native: $(NATIVE_OBJS)

build-native-san: $(NATIVE_SAN_OBJS)

$(SAN_DIR)/aurora_fusion.o: native/aurora_fusion.c native/aurora_fusion.h
	@mkdir -p $(SAN_DIR)
	$(CC) -O1 -g -Wall -Wextra -Werror -Wpedantic -Wconversion -Wshadow -std=c11 -D_GNU_SOURCE $(SAN_FLAGS) -c $< -o $@

test-native: build-native-san $(SAN_DIR)/aurora_shield.o $(SAN_DIR)/aurora_fusion.o
	@mkdir -p $(SAN_DIR)
	$(CC) -O1 -g -Wall -Wextra -Werror -std=c11 -D_GNU_SOURCE -Inative $(SAN_FLAGS) $(LLHTTP_CFLAGS) \
		tests/native/test_http_parser.c $(SAN_DIR)/aurora_http.o $(SAN_DIR)/aurora_sys.o \
		$(LINKER) $(SAN_FLAGS) $(LLHTTP_LIBS) -o $(SAN_DIR)/test_http_parser
	$(SAN_DIR)/test_http_parser
	$(CC) -O1 -g -Wall -Wextra -Werror -std=c11 -D_GNU_SOURCE -Inative $(SAN_FLAGS) $(LLHTTP_CFLAGS) \
		tests/native/test_sys_confinement.c $(SAN_DIR)/aurora_sys.o \
		$(LINKER) $(SAN_FLAGS) -o $(SAN_DIR)/test_sys_confinement
	$(SAN_DIR)/test_sys_confinement
	$(CC) -O1 -g -Wall -Wextra -Werror -std=c11 -D_GNU_SOURCE -Inative $(SAN_FLAGS) \
		tests/native/test_shield.c $(SAN_DIR)/aurora_shield.o \
		$(LINKER) $(SAN_FLAGS) -o $(SAN_DIR)/test_shield
	$(SAN_DIR)/test_shield
	$(CC) -O1 -g -Wall -Wextra -Werror -std=c11 -D_GNU_SOURCE -Inative $(SAN_FLAGS) \
		tests/native/test_fusion_policy.c $(SAN_DIR)/aurora_fusion.o \
		$(LINKER) $(SAN_FLAGS) -o $(SAN_DIR)/test_fusion_policy
	$(SAN_DIR)/test_fusion_policy

test-unit: build-native
	@mkdir -p build/unit
	$(PYTHON) src/cli/aurora.py build-file tests/unit/test_aurora_core.artha --opt=dev --verify-ir -o build/unit/test_aurora_core_dev
	build/unit/test_aurora_core_dev

test-unit-o3: build-native
	@mkdir -p build/unit
	$(PYTHON) src/cli/aurora.py build-file tests/unit/test_aurora_core.artha --opt=o3 --verify-ir -o build/unit/test_aurora_core_o3
	build/unit/test_aurora_core_o3

test-native-replay:
	$(PYTHON) tests/unit/test_native_replay.py

test-bugreport:
	$(PYTHON) tests/unit/test_bugreport.py

test-replay-send:
	$(PYTHON) tests/unit/test_replay_send.py

test-phase2:
	$(PYTHON) tests/unit/test_phase2.py

test-replay:
	$(PYTHON) tests/unit/test_replay.py

test-unit-san: build-native-san
	@mkdir -p $(SAN_DIR)
	$(PYTHON) src/cli/aurora.py build-file tests/unit/test_aurora_core.artha --opt=dev --verify-ir --sanitize -o $(SAN_DIR)/test_aurora_core_san
	$(SAN_DIR)/test_aurora_core_san

examples: check-deps
	$(PYTHON) src/cli/aurora.py build examples/static-site --profile=$(PROFILE)
	$(PYTHON) src/cli/aurora.py build examples/fullstack-app --profile=$(PROFILE)
	$(PYTHON) src/cli/aurora.py build examples/artha-ui-app --profile=$(PROFILE)
	$(PYTHON) src/cli/aurora.py build benchmarks/bench_app --profile=$(PROFILE)

test-integration: examples
	$(PYTHON) tests/integration/run_integration.py --profile=$(PROFILE)

test: check-deps test-native test-unit test-unit-o3 test-unit-san test-replay test-phase2 test-bugreport test-replay-send test-native-replay test-integration

bench:
	$(MAKE) PROFILE=release examples
	$(PYTHON) benchmarks/run_benchmarks.py

ci:
	$(MAKE) check-deps
	$(MAKE) test-native
	$(MAKE) test-unit
	$(MAKE) test-unit-o3
	$(MAKE) test-unit-san
	$(MAKE) PROFILE=dev test-integration
	$(MAKE) PROFILE=release test-integration

clean:
	rm -rf build/
