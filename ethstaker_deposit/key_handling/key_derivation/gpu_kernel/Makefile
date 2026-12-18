# Builds the CUDA fatbin embedded by internal/gpu/kernel.
#
# The outputs (fatbin/vrf.fatbin.gz and fatbin/SOURCE.sha256) are COMMITTED, so a plain
# 'go build' or 'go install' yields a CUDA-capable binary without any toolkit. The build is
# deterministic: no debug or line info, sources passed by relative path, gzip without name
# or timestamp, stable architecture order. The committed files are built in the container
# of the Dockerfile next to this file, which pins the toolkit (CUDA 12.8, the last line
# that targets sm_50 .. sm_120).
#
# In the pinned container (needs docker, no CUDA toolkit):
#
#   make docker               # rebuild fatbin/, this is what gets committed
#   make docker-check         # rebuild and compare with the committed fatbin/
#
# With a local nvcc (experiments):
#
#   make                      # every arch of CUDA_ARCHS plus PTX for the newest one
#   make CUDA_ARCHS=86        # one arch plus its PTX (never commit this)
#   make check                # rebuild into a temporary directory, compare with fatbin/
#   make clean                # remove the build output
#
# Archs the installed nvcc does not know are dropped (CUDA 13 no longer has sm_50 .. sm_70),
# so a build with another toolkit differs from the committed one and fails 'make check'.
NVCC       ?= nvcc
CUDA_ARCHS ?= 50 52 60 61 70 75 80 86 89 90 100 120
NVCC_FLAGS ?= -O3
OUT_DIR    ?= fatbin
DOCKER     ?= docker

# Extra 'docker build' flags, CI passes its layer cache here (--cache-from / --cache-to).
DOCKER_BUILD_FLAGS ?=

# nvcc output can depend on the host architecture, so the container always runs as amd64.
DOCKER_BUILD := $(DOCKER) build --platform linux/amd64 $(DOCKER_BUILD_FLAGS)

SOURCES := platform.h vrf.h xmss.h vrf.cu
FATBIN  := $(OUT_DIR)/vrf.fatbin.gz
SUMFILE := $(OUT_DIR)/SOURCE.sha256

SUPPORTED := $(shell $(NVCC) --list-gpu-arch 2>/dev/null | sed 's/compute_//')
ARCHS     := $(foreach a,$(CUDA_ARCHS),$(filter $(a),$(SUPPORTED)))
SKIPPED   := $(filter-out $(ARCHS),$(CUDA_ARCHS))
MAXARCH   := $(lastword $(ARCHS))
GENCODE   := $(foreach a,$(ARCHS),-gencode arch=compute_$(a),code=sm_$(a)) \
             -gencode arch=compute_$(MAXARCH),code=compute_$(MAXARCH)

.PHONY: all info check docker docker-check clean

all: info $(FATBIN)

info:
	@if [ -z "$(strip $(ARCHS))" ]; then \
		echo "none of CUDA_ARCHS='$(CUDA_ARCHS)' is supported by '$(NVCC)' (supports: $(SUPPORTED))" >&2; \
		echo "build the kernel with 'make kernels-docker' in the repository root" >&2; \
		exit 1; \
	fi
	@echo "nvcc:  $(NVCC)"
	@echo "archs: $(ARCHS) + ptx $(MAXARCH)$(if $(SKIPPED), (not supported by this nvcc: $(SKIPPED)))"

# The uncompressed fatbin does not stay behind: gzip replaces it with the .gz.
$(FATBIN): $(SOURCES) | info
	@mkdir -p $(OUT_DIR)
	$(NVCC) -fatbin $(NVCC_FLAGS) $(GENCODE) -o $(OUT_DIR)/vrf.fatbin vrf.cu
	gzip -9 -n -f $(OUT_DIR)/vrf.fatbin
	cat $(SOURCES) | sha256sum | cut -d' ' -f1 > $(SUMFILE)
	@ls -l $@

# Rebuild into a temporary directory next to the sources (never /tmp) and compare with the
# committed files. Needs the toolkit the committed fatbin was built with.
check:
	@tmp=$$(mktemp -d "$(CURDIR)/.check.XXXXXX") || exit 1; \
	trap 'rm -rf "$$tmp"' EXIT; \
	$(MAKE) --no-print-directory -B OUT_DIR="$$tmp" all >/dev/null || exit 1; \
	rc=0; \
	for f in vrf.fatbin.gz SOURCE.sha256; do \
		if cmp -s "$$tmp/$$f" "fatbin/$$f"; then \
			echo "OK      fatbin/$$f"; \
		else \
			echo "DIFFERS fatbin/$$f (rebuilt $$(sha256sum < "$$tmp/$$f" | cut -c1-16)," \
				"committed $$(sha256sum < "fatbin/$$f" 2>/dev/null | cut -c1-16))"; \
			rc=1; \
		fi; \
	done; \
	exit $$rc

# Build in the pinned container and export the two files into fatbin/.
docker:
	$(DOCKER_BUILD) --target fatbin --output type=local,dest=fatbin .
	@ls -l $(FATBIN) $(SUMFILE)

# Run 'make check' in the pinned container: the build fails when the files differ. Nothing
# is exported, the toolchain only stays in the build cache.
docker-check:
	$(DOCKER_BUILD) --target check --output type=cacheonly --progress=plain .

clean:
	rm -f fatbin/vrf.fatbin fatbin/vrf.fatbin.gz fatbin/SOURCE.sha256
