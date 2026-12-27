# Vendored GPU kernel

These files are copied, unmodified, from [ethpandaops/eth2-val-tools](https://github.com/ethpandaops/eth2-val-tools) at commit [`9886d067da5216740b0d776cab9d8e344360435e`](https://github.com/ethpandaops/eth2-val-tools/tree/9886d067da5216740b0d776cab9d8e344360435e/internal/gpu) (2026-12-16), under the MIT license in [LICENSE](LICENSE). Nothing is fetched at build or run time: upstream changes arrive only by copying them in again.

| Upstream | Here |
|---|---|
| `internal/gpu/kernel/` (sources, `Makefile`, `Dockerfile`, `.gitattributes`, `fatbin/`) | `gpu_kernel/` |
| `internal/gpu/metal/vrf.metal`, `xmss_prelude.metal`, `xmss_entry.metal` | `gpu_kernel/metal/` |

`fatbin/vrf.fatbin.gz` is upstream's CUDA build of the sources. It is reproducible: `make docker-check` in this folder rebuilds it in upstream's pinned CUDA 12.8 container and compares it with the committed file. Run it after every update.

To update:

1. Copy the files above from a newer upstream commit, unmodified, and put its hash and date here.
2. `make docker-check` in this folder.
3. `pytest tests/test_key_handling/test_key_derivation/test_pq_gpu.py`: it checks the kernel against eth-xmss-vrf, compiled for the CPU, and on a GPU where there is one.
4. On a machine with a GPU, `LEANXMSS_GPU_TEST=1 pytest tests/test_key_handling/test_key_derivation/test_pq_gpu.py`: a full key against its test vectors, in minutes.
