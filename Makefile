# Project Aurora — Reproducible Build, Test & Benchmark Makefile
# Requires: arthac 0.3.0 (a149cf5), clang, mold (or lld), pkg-config, libllhttp 9.3.x, OpenSSL, zlib. Python is for reference tests and benchmarks.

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

CLI := build/aurora
INSPECTOR := build/aurora-inspector
TOOLCHAIN := $(filter-out src/toolchain/replay_send.artha src/toolchain/inspector_main.artha,$(wildcard src/toolchain/*.artha))
WEBKIT_OK := $(shell pkg-config --exists gtk+-3.0 webkit2gtk-4.1 2>/dev/null && echo 1 || echo 0)
WEBKIT_CFLAGS := $(shell pkg-config --cflags gtk+-3.0 webkit2gtk-4.1 2>/dev/null)
WEBKIT_LIBS := $(shell pkg-config --libs gtk+-3.0 webkit2gtk-4.1 2>/dev/null)
PREFIX ?= $(HOME)/.local
export ARTHAC

.PHONY: bootstrap install test-toolchain test-showcase test-flagship inspector
all: bootstrap check-deps build-native examples

ifeq ($(WEBKIT_OK),1)
bootstrap: $(CLI) $(INSPECTOR) build/aurora-replay-capture build/aurora-replay-export
else
bootstrap: $(CLI) build/aurora-replay-capture build/aurora-replay-export
endif

inspector: $(INSPECTOR)

ARTHA_STDLIB ?= $(abspath ../torsu/stdlib)
SHIMS := $(addprefix build/stdlib/,artha_sys_linux.o artha_crypto.o artha_compress.o artha_tls.o)
build/stdlib/%.o: $(ARTHA_STDLIB)/native/%.c $(ARTHA_STDLIB)/native/artha_sys.h
	@mkdir -p build/stdlib
	$(CC) -O2 -ffunction-sections -fdata-sections -fPIC -D_GNU_SOURCE -c $< -o $@

build/libartha-runtime.a: $(SHIMS)
	ar rcs $@ $^


$(CLI): $(TOOLCHAIN) build/libartha-runtime.a native/aurora_replay_transport.c native/aurora_http.c native/aurora_http.h
	@mkdir -p build
	$(ARTHAC) src/toolchain/main.artha --verify-ir --opt=dev --emit-obj -o $@.o
	$(CC) -O2 -D_GNU_SOURCE $(LLHTTP_CFLAGS) $@.o native/aurora_replay_transport.c native/aurora_http.c build/libartha-runtime.a $(LINKER) $(LLHTTP_LIBS) -lm -lpthread -lcrypto -lz -o $@

$(INSPECTOR): src/toolchain/inspector_main.artha $(TOOLCHAIN) build/libartha-runtime.a native/aurora_inspector_host.c native/aurora_sys.c native/aurora_sys.h
	@mkdir -p build
	$(ARTHAC) src/toolchain/inspector_main.artha --verify-ir --opt=dev --emit-obj -o $@.o
	$(CC) -O2 -Wall -Wextra -Werror -D_GNU_SOURCE -Inative $(WEBKIT_CFLAGS) -c native/aurora_inspector_host.c -o build/aurora_inspector_host.o
	$(CC) -O2 -Wall -Wextra -Werror -D_GNU_SOURCE -Inative -c native/aurora_sys.c -o build/aurora_sys_insp.o
	$(CC) -O2 -D_GNU_SOURCE $@.o build/aurora_inspector_host.o build/aurora_sys_insp.o build/libartha-runtime.a $(LINKER) -Wl,--gc-sections $(WEBKIT_LIBS) -lm -lpthread -lcrypto -lz -o $@

build/aurora-replay-%: src/toolchain/replay_%.artha $(TOOLCHAIN)
	@mkdir -p build
	$(ARTHAC) $< --verify-ir --opt=dev -o $@

# Source-linked install. The checkout supplies the framework sources and native adapters.
install: bootstrap
	install -d "$(PREFIX)/bin"
	ln -sfn "$(CURDIR)/$(CLI)" "$(PREFIX)/bin/aurora"
	if [ -x "$(CURDIR)/$(INSPECTOR)" ]; then ln -sfn "$(CURDIR)/$(INSPECTOR)" "$(PREFIX)/bin/aurora-inspector"; fi

test-flagship: bootstrap
	$(PYTHON) tests/unit/test_flagship_tooling.py
	$(PYTHON) tests/unit/test_zero_port.py
	$(PYTHON) tests/test_windows_fusion.py

test-toolchain: bootstrap
	$(PYTHON) tests/integration/test_toolchain.py

test-showcase: bootstrap
	$(CLI) build examples/showcase --profile=release
	$(PYTHON) tests/integration/test_showcase.py


check-deps: bootstrap
	$(CLI) doctor --toolchain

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

test-unit: bootstrap build-native
	@mkdir -p build/unit
	$(CLI) build-file tests/unit/test_aurora_core.artha --opt=dev --verify-ir -o build/unit/test_aurora_core_dev
	build/unit/test_aurora_core_dev

test-unit-o3: bootstrap build-native
	@mkdir -p build/unit
	$(CLI) build-file tests/unit/test_aurora_core.artha --opt=o3 --verify-ir -o build/unit/test_aurora_core_o3
	build/unit/test_aurora_core_o3

test-native-replay: bootstrap
	$(PYTHON) tests/unit/test_native_replay.py

test-bugreport:
	$(PYTHON) tests/unit/test_bugreport.py

test-replay-send:
	$(PYTHON) tests/unit/test_replay_send.py

test-phase2:
	$(PYTHON) tests/unit/test_phase2.py

test-replay:
	$(PYTHON) tests/unit/test_replay.py

test-unit-san: bootstrap build-native-san
	@mkdir -p $(SAN_DIR)
	$(CLI) build-file tests/unit/test_aurora_core.artha --opt=dev --verify-ir --sanitize -o $(SAN_DIR)/test_aurora_core_san
	$(SAN_DIR)/test_aurora_core_san

examples: check-deps
	$(CLI) build examples/static-site --profile=$(PROFILE)
	$(CLI) build examples/fullstack-app --profile=$(PROFILE)
	$(CLI) build examples/artha-ui-app --profile=$(PROFILE)
	$(CLI) build benchmarks/bench_app --profile=$(PROFILE)

test-integration: examples
	$(PYTHON) tests/integration/run_integration.py --profile=$(PROFILE)

test: check-deps test-toolchain test-flagship test-native test-unit test-unit-o3 test-unit-san test-replay test-phase2 test-bugreport test-replay-send test-native-replay test-integration test-showcase

bench:
	$(MAKE) PROFILE=release examples
	$(PYTHON) benchmarks/run_benchmarks.py

ci:
	$(MAKE) PROFILE=dev test
	$(MAKE) PROFILE=release test-integration

clean:
	rm -rf build/

.PHONY: fuzz-http
fuzz-http:
	@mkdir -p build/fuzz/corpus
	printf 'GET / HTTP/1.1\r\nHost: localhost\r\n\r\n' > build/fuzz/corpus/get
	$(CC) -O1 -g -D_GNU_SOURCE -Inative $(SAN_FLAGS) -fsanitize=fuzzer $(LLHTTP_CFLAGS) tests/native/fuzz_http.c native/aurora_http.c $(LLHTTP_LIBS) -o build/fuzz/http
	build/fuzz/http -runs=1000000 -max_len=4096 -seed=42 build/fuzz/corpus
