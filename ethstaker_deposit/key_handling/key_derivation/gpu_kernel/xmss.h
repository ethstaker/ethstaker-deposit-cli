/*
 * xmss.h - the tree of a leanXMSS key on Keccak-256, shared by all kernels.
 * Requires platform.h, keccak_f(s), Keccak-f[1600] on a 25-lane state, and keccak_f5(s),
 * the same for a state of which only lanes 0..4 are read afterwards: vrf.h, or the Metal
 * shader's. No includes, no compiler switches, no C++.
 *
 * All values are little-endian u64 lanes. A node is 20 bytes, held in PQXMSS_NODE_LANES
 * lanes whose last 4 bytes are zero. Pointer arguments are private (stack) memory,
 * declared with PQVRF_PTR: an entry point copies what it reads from a device buffer.
 *
 *   xmss_leaf(key, e, out)                 out = leaf e, the public key of one-time key e
 *   xmss_node(key, level, j, l, r, out)    out = node j of level, the parent of l and r
 *
 * key is the public parameter P of the key (20 bytes, lanes 0..2) and its seed S (32
 * bytes, lanes 3..6). With n = 20 bytes and A a 22-byte address
 * (0 (1) | 0 (8) | type (1) | keypair (4) | word2 (4) | word3 (4), big endian):
 *
 *   Th(P, A, x)    the first n bytes of Keccak-256(P | A | x)
 *   chain starts   SHAKE256(P | A(5, e, 0, 0) | S) read to 80 n bytes, n per chain
 *   chain step     Th(P, A(0, e, chain, step), value), 3 steps per chain
 *   leaf e         Th(P, A(1, e, 0, 0), the 80 chain ends)
 *   node           Th(P, A(2, 0, level, j), l | r)
 *
 * P | A is 42 bytes, 5 lanes and 2 bytes, so a value after it starts at bit 16 of lane 5.
 * The starts of the chains are read from the squeezed SHAKE256 state, and the ends of
 * the chains absorbed into the state of the leaf's hash, in 16-bit words, 10 a value:
 * both states are permuted when their rate of 68 words is used up.
 *
 * The committed CUDA fatbin is built from platform.h, vrf.h, xmss.h and vrf.cu: after an
 * edit of one of them run 'make kernels-docker' in the repository root and commit fatbin/.
 */
#ifndef PQVRF_XMSS_H
#define PQVRF_XMSS_H

#define PQXMSS_NODE_LANES 3
#define PQXMSS_VALUE_WORDS 10
#define PQXMSS_RATE_WORDS 68
#define PQXMSS_CHAINS 80
#define PQXMSS_STEPS 3
#define PQXMSS_LOW_WORD ((u64)0xffffUL)
#define PQXMSS_LOW_HALF ((u64)0xffffffffUL)

/* The 16-bit word of P | A at which the values of Th start. */
#define PQXMSS_PREFIX_WORDS 21

/* The last byte of the rate (byte 135) carries the final padding bit. */
#define PQXMSS_PAD_END ((u64)0x80UL << 56)

/* The address types. */
#define PQXMSS_ADRS_CHAIN 0
#define PQXMSS_ADRS_WOTS_PK 1
#define PQXMSS_ADRS_TREE 2
#define PQXMSS_ADRS_WOTS_PRF 5

/* A 32-bit value as its 4 big-endian bytes in the low half of a little-endian lane. */
#define PQXMSS_BE32(x) \
    ((u64)((((x) >> 24) & 0xffU) | (((x) >> 8) & 0xff00U) | (((x) << 8) & 0xff0000U) | (((x) << 24) & 0xff000000U)))

/*
 * Lanes 0..5 of a block that starts with P | A(type, keypair, word2, word3): the type
 * is byte 29, the keypair bytes 30..33, word2 bytes 34..37 and word3 bytes 38..41.
 */
PQVRF_FN void xmss_prefix(PQVRF_PTR u64 *s, PQVRF_PTR u64 *key, u32 type, u32 keypair, u32 word2, u32 word3) {
    u64 kp = PQXMSS_BE32(keypair);
    u64 w3 = PQXMSS_BE32(word3);
    for (int k = 0; k < 25; k++) s[k] = 0;
    s[0] = key[0];
    s[1] = key[1];
    s[2] = key[2];
    s[3] = ((u64)type << 40) | ((kp & PQXMSS_LOW_WORD) << 48);
    s[4] = (kp >> 16) | (PQXMSS_BE32(word2) << 16) | ((w3 & PQXMSS_LOW_WORD) << 48);
    s[5] = w3 >> 16;
}

PQVRF_FN void xmss_leaf(PQVRF_PTR u64 *key, u32 e, PQVRF_PTR u64 *out) {
    u64 prf[25];
    u64 pk[25];
    u32 rpos = 0;
    u32 apos = PQXMSS_PREFIX_WORDS;

    /* The starts of the chains: SHAKE256(P | A(WOTS_PRF, e) | S), its first block. */
    xmss_prefix(prf, key, PQXMSS_ADRS_WOTS_PRF, e, 0, 0);
    prf[5] |= key[3] << 16;
    for (int k = 0; k < 3; k++) prf[6 + k] = (key[3 + k] >> 48) | (key[4 + k] << 16);
    prf[9] = (key[6] >> 48) | ((u64)0x1fUL << 16);
    prf[16] = PQXMSS_PAD_END;
    keccak_f(prf);

    /* The hash of the leaf: Keccak-256 of P | A(WOTS_PK, e), then the chain ends. */
    xmss_prefix(pk, key, PQXMSS_ADRS_WOTS_PK, e, 0, 0);

    for (u32 chain = 0; chain < PQXMSS_CHAINS; chain++) {
        u64 v[PQXMSS_NODE_LANES];
        for (int k = 0; k < PQXMSS_NODE_LANES; k++) v[k] = 0;
        for (u32 w = 0; w < PQXMSS_VALUE_WORDS; w++) {
            if (rpos == PQXMSS_RATE_WORDS) {
                keccak_f(prf);
                rpos = 0;
            }
            v[w >> 2] |= ((prf[rpos >> 2] >> (16 * (rpos & 3))) & PQXMSS_LOW_WORD) << (16 * (w & 3));
            rpos++;
        }
        for (u32 step = 0; step < PQXMSS_STEPS; step++) {
            u64 s[25];
            xmss_prefix(s, key, PQXMSS_ADRS_CHAIN, e, chain, step);
            s[5] |= v[0] << 16;
            s[6] = (v[0] >> 48) | (v[1] << 16);
            s[7] = (v[1] >> 48) | (v[2] << 16) | ((u64)0x01UL << 48);
            s[16] = PQXMSS_PAD_END;
            keccak_f5(s);
            v[0] = s[0];
            v[1] = s[1];
            v[2] = s[2] & PQXMSS_LOW_HALF;
        }
        for (u32 w = 0; w < PQXMSS_VALUE_WORDS; w++) {
            if (apos == PQXMSS_RATE_WORDS) {
                keccak_f(pk);
                apos = 0;
            }
            pk[apos >> 2] ^= ((v[w >> 2] >> (16 * (w & 3))) & PQXMSS_LOW_WORD) << (16 * (apos & 3));
            apos++;
        }
    }

    /* 42 + 80 * 20 bytes are 12 blocks and 10 bytes: the padding starts in lane 1. */
    pk[apos >> 2] ^= (u64)0x01UL << (16 * (apos & 3));
    pk[16] ^= PQXMSS_PAD_END;
    keccak_f5(pk);
    out[0] = pk[0];
    out[1] = pk[1];
    out[2] = pk[2] & PQXMSS_LOW_HALF;
}

PQVRF_FN void xmss_node(PQVRF_PTR u64 *key, u32 level, u32 j, PQVRF_PTR u64 *l, PQVRF_PTR u64 *r, PQVRF_PTR u64 *out) {
    u64 s[25];
    xmss_prefix(s, key, PQXMSS_ADRS_TREE, 0, level, j);
    s[5] |= l[0] << 16;
    s[6] = (l[0] >> 48) | (l[1] << 16);
    s[7] = (l[1] >> 48) | (l[2] << 16) | (r[0] << 48);
    s[8] = (r[0] >> 16) | (r[1] << 48);
    s[9] = (r[1] >> 16) | (r[2] << 48);
    s[10] = (r[2] >> 16) | ((u64)0x01UL << 16);
    s[16] = PQXMSS_PAD_END;
    keccak_f5(s);
    out[0] = s[0];
    out[1] = s[1];
    out[2] = s[2] & PQXMSS_LOW_HALF;
}

#endif /* PQVRF_XMSS_H */
