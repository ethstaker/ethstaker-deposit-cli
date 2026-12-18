# syntax=docker/dockerfile:1
#
# Toolchain and build of the committed CUDA fatbin (fatbin/vrf.fatbin.gz, fatbin/SOURCE.sha256).
# The build context is this directory. Use it through the Makefile next to it:
#
#   make docker          # rebuild fatbin/ in this container
#   make docker-check    # rebuild in this container and compare with the committed fatbin/
#
# Everything that decides the bytes of the fatbin is pinned here: the base image by digest
# and nvcc by package version. CUDA 12.8 is the last toolkit line that targets sm_50 .. sm_120.
# The platform is fixed to linux/amd64 by the Makefile, on arm64 hosts the build is emulated.

ARG CUDA_BASE=nvidia/cuda:12.8.1-base-ubuntu22.04@sha256:001469ea0f3dec85a1ca929aeea3b58ae369d4c11228b10aec1f642bb6ca7a6f

# toolchain: nvcc, the host preprocessor it calls, make and the kernel sources
FROM ${CUDA_BASE} AS toolchain
ARG NVCC_VERSION=12.8.93-1
RUN apt-get update \
 && apt-get install -y --no-install-recommends \
      cuda-nvcc-12-8=${NVCC_VERSION} g++ make \
 && rm -rf /var/lib/apt/lists/*
WORKDIR /kernel
COPY Makefile platform.h vrf.h xmss.h vrf.cu ./

# build: compile the fatbin
FROM toolchain AS build
RUN make OUT_DIR=/out

# check: compile again and compare with the committed files, the build fails when they differ
FROM toolchain AS check
COPY fatbin/ fatbin/
RUN make check

# fatbin: only the build output, for `docker build --output`
FROM scratch AS fatbin
COPY --from=build /out/vrf.fatbin.gz /out/SOURCE.sha256 /
