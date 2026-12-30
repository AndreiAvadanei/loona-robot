CXX            ?= g++
PYTHON         ?= python3
EXTRA_CXXFLAGS ?=
ENABLE_AV      ?= 0
MII_APP_DIR    ?= /app/MII/1.5.22.MII

UNAME_S        := $(shell uname -s)
CXXFLAGS := -std=c++17 -O2 -Wall -Wextra -Iinclude $(EXTRA_CXXFLAGS)
LDFLAGS  := -pthread -ldl
SQLITE_LDFLAGS := -lsqlite3
HAL_RPATH_LDFLAGS :=
PERC_RPATH_LDFLAGS :=

ifeq ($(UNAME_S),Linux)
# Use --disable-new-dtags so ELF emits DT_RPATH (transitively inherited by dlopen()'d vendor .so deps),
# not DT_RUNPATH (which glibc ld.so does NOT propagate to transitive DT_NEEDED of dlopen() targets).
HAL_RPATH_LDFLAGS  := -Wl,--disable-new-dtags,-rpath,/lib/hbmedia:/lib/hbbpu:/lib/sensorlib:/etc/vio:/etc/cam
PERC_RPATH_LDFLAGS := -Wl,--disable-new-dtags,-rpath,$(MII_APP_DIR)/lib:/lib/hbmedia:/lib/hbbpu:/lib/sensorlib:/etc/vio:/etc/cam
endif

ifeq ($(ENABLE_AV),1)
CXXFLAGS += -DLOONA_HAVE_AV -DLOONA_HAVE_ALSA
LDFLAGS  += -lavformat -lavcodec -lavutil -lswscale -lswresample -lasound
endif

HEADERS := $(wildcard include/loona_hal/*.hpp)

HAL_CORE_SRCS := \
	src/rotating_logger.cpp \
	src/spi_protocol.cpp \
	src/lpc54113_client.cpp \
	src/th1520_client.cpp \
	src/sysfs_hw.cpp \
	src/sensor_filters.cpp \
	src/txt_script.cpp \
	src/face_theme_engine.cpp \
	src/display_player.cpp

BEHAVIOR_SRCS := \
	src/material_db.cpp \
	src/behavior_engine.cpp \
	src/hw_backend.cpp \
	src/spatial_motion.cpp \
	src/manual_drive.cpp \
	src/ipc_server.cpp \
	src/robot_config.cpp \
	src/status_ui.cpp

PERCEPTION_SRCS := \
	src/rotating_logger.cpp \
	src/alg_registry.cpp \
	src/perception_runtime.cpp \
	src/ipc_server.cpp \
	src/robot_config.cpp \
	src/spi_protocol.cpp \
	src/sensor_filters.cpp \
	src/sysfs_hw.cpp

BUILD_DIR       ?= build/host
POC_BIN         := $(BUILD_DIR)/loona-hald-poc
HALD_BIN        := $(BUILD_DIR)/loona-hald
PERCEPTION_BIN  := $(BUILD_DIR)/loona-perceptiond
TEST_HAL_BIN    := $(BUILD_DIR)/test_hal_protocol
TEST_BEH_BIN    := $(BUILD_DIR)/test_behavior_engine
TEST_IPC_BIN    := $(BUILD_DIR)/test_daemon_ipc
TEST_EXH_BIN    := $(BUILD_DIR)/test_exhaustive_compat
TEST_SPM_BIN    := $(BUILD_DIR)/test_spatial_motion
FACE_THEME_BIN  := $(BUILD_DIR)/test_face_theme

.PHONY: all daemons tests test test-python clean

all: $(POC_BIN) $(HALD_BIN) $(PERCEPTION_BIN)

daemons: $(HALD_BIN) $(PERCEPTION_BIN)

tests: $(TEST_HAL_BIN) $(TEST_BEH_BIN) $(TEST_IPC_BIN) $(TEST_EXH_BIN) $(TEST_SPM_BIN) $(FACE_THEME_BIN)

$(BUILD_DIR):
	mkdir -p $(BUILD_DIR)

$(POC_BIN): $(HAL_CORE_SRCS) src/main.cpp $(HEADERS) Makefile | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) -o $@ $(HAL_CORE_SRCS) src/main.cpp $(LDFLAGS) $(HAL_RPATH_LDFLAGS)

$(HALD_BIN): $(HAL_CORE_SRCS) $(BEHAVIOR_SRCS) src/hald_main.cpp $(HEADERS) Makefile | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) -o $@ $(HAL_CORE_SRCS) $(BEHAVIOR_SRCS) src/hald_main.cpp $(LDFLAGS) $(SQLITE_LDFLAGS) $(HAL_RPATH_LDFLAGS)

$(PERCEPTION_BIN): $(PERCEPTION_SRCS) src/perception_main.cpp $(HEADERS) Makefile | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) -o $@ $(PERCEPTION_SRCS) src/perception_main.cpp -pthread -ldl $(PERC_RPATH_LDFLAGS)

$(TEST_HAL_BIN): $(HAL_CORE_SRCS) tests/test_hal_protocol.cpp tests/rootfs.hpp $(HEADERS) | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) -o $@ $(HAL_CORE_SRCS) tests/test_hal_protocol.cpp $(LDFLAGS)

$(TEST_BEH_BIN): $(HAL_CORE_SRCS) $(BEHAVIOR_SRCS) src/alg_registry.cpp src/perception_runtime.cpp tests/test_behavior_engine.cpp tests/rootfs.hpp $(HEADERS) Makefile | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) -o $@ $(HAL_CORE_SRCS) $(BEHAVIOR_SRCS) src/alg_registry.cpp src/perception_runtime.cpp tests/test_behavior_engine.cpp $(LDFLAGS) $(SQLITE_LDFLAGS)

$(TEST_IPC_BIN): src/rotating_logger.cpp src/ipc_server.cpp src/alg_registry.cpp src/spi_protocol.cpp tests/test_daemon_ipc.cpp tests/rootfs.hpp $(HEADERS) | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) -o $@ src/rotating_logger.cpp src/ipc_server.cpp src/alg_registry.cpp src/spi_protocol.cpp tests/test_daemon_ipc.cpp -pthread

$(TEST_EXH_BIN): $(HAL_CORE_SRCS) $(BEHAVIOR_SRCS) src/alg_registry.cpp src/perception_runtime.cpp tests/test_exhaustive_compat.cpp tests/rootfs.hpp $(HEADERS) Makefile | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) -o $@ $(HAL_CORE_SRCS) $(BEHAVIOR_SRCS) src/alg_registry.cpp src/perception_runtime.cpp tests/test_exhaustive_compat.cpp $(LDFLAGS) $(SQLITE_LDFLAGS)

$(TEST_SPM_BIN): $(HAL_CORE_SRCS) $(BEHAVIOR_SRCS) tests/test_spatial_motion.cpp $(HEADERS) Makefile | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) -o $@ $(HAL_CORE_SRCS) $(BEHAVIOR_SRCS) tests/test_spatial_motion.cpp $(LDFLAGS) $(SQLITE_LDFLAGS)

$(FACE_THEME_BIN): $(HAL_CORE_SRCS) tests/test_face_theme.cpp $(HEADERS) Makefile | $(BUILD_DIR)
	$(CXX) $(CXXFLAGS) -o $@ $(HAL_CORE_SRCS) tests/test_face_theme.cpp $(LDFLAGS)

test: all tests
	$(POC_BIN) --self-test
	$(TEST_HAL_BIN)
	$(TEST_BEH_BIN)
	$(TEST_EXH_BIN)
	$(TEST_SPM_BIN)
	$(FACE_THEME_BIN)
	$(TEST_IPC_BIN) $(HALD_BIN) $(PERCEPTION_BIN)

# Every suite in its own process; all of them run even when one fails
test-python:
	@failed=; for t in tests/test_*.py; do echo "==== $$t"; $(PYTHON) $$t || failed="$$failed $$t"; done; \
	[ -z "$$failed" ] || { echo "FAILED:$$failed"; exit 1; }

clean:
	rm -rf build
