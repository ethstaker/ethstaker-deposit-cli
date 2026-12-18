
// The tree of a leanXMSS key. The code is xmss.h of the kernel package, the one the
// CUDA and OpenCL kernels are built from, which follows this prelude: the prelude is
// what platform.h and vrf.h are to xmss.h there. xmss.h works on plain 64-bit lanes,
// so its keccak_f splits them into the interleaved words of the keccak_f above and
// joins them again.
typedef ulong u64;
typedef uint u32;

#define PQVRF_FN static inline
#define PQVRF_PTR thread

// The inverse of squeeze(): the bits of x at the even bits of the result.
static inline ulong spread(uint x) {
    ulong v = x;
    v = (v | (v << 16)) & 0x0000FFFF0000FFFFul;
    v = (v | (v << 8)) & 0x00FF00FF00FF00FFul;
    v = (v | (v << 4)) & 0x0F0F0F0F0F0F0F0Ful;
    v = (v | (v << 2)) & 0x3333333333333333ul;
    v = (v | (v << 1)) & 0x5555555555555555ul;
    return v;
}

static inline void keccak_f(thread ulong *s) {
    uint e[25], o[25];
    for (int k = 0; k < 25; k++) il(s[k], e[k], o[k]);
    keccak_f(e, o);
    for (int k = 0; k < 25; k++) s[k] = spread(e[k]) | (spread(o[k]) << 1);
}

// keccak_f for a state of which only lanes 0..4 are read afterwards. xmss.h asks for it
// where the kernels of vrf.h skip most of the last round; here it is the whole
// permutation.
static inline void keccak_f5(thread ulong *s) {
    keccak_f(s);
}

