
// Thread tid writes leaf first + base + tid of the key to node base + tid of out. key is
// the public parameter (lanes 0..2) and the seed (lanes 3..6) of the key; a node is 3
// lanes.
kernel void xmss_leaves(constant ulong *key [[buffer(0)]], device ulong *out [[buffer(1)]],
                        constant uint &base [[buffer(2)]], constant uint &first [[buffer(3)]],
                        uint tid [[thread_position_in_grid]]) {
    uint slot = base + tid;
    ulong k[7];
    ulong leaf[PQXMSS_NODE_LANES];
    for (int n = 0; n < 7; n++) k[n] = key[n];
    xmss_leaf(k, first + slot, leaf);
    for (int n = 0; n < PQXMSS_NODE_LANES; n++) out[PQXMSS_NODE_LANES * slot + n] = leaf[n];
}

// Thread i writes node first + i of level, the parent of in node 2i and in node 2i + 1,
// to out node i.
kernel void xmss_reduce(constant ulong *key [[buffer(0)]], device const ulong *in [[buffer(1)]],
                        device ulong *out [[buffer(2)]], constant uint &level [[buffer(3)]],
                        constant uint &first [[buffer(4)]], uint i [[thread_position_in_grid]]) {
    ulong k[7];
    ulong l[PQXMSS_NODE_LANES], r[PQXMSS_NODE_LANES], o[PQXMSS_NODE_LANES];
    for (int n = 0; n < 7; n++) k[n] = key[n];
    for (int n = 0; n < PQXMSS_NODE_LANES; n++) {
        l[n] = in[2 * PQXMSS_NODE_LANES * i + n];
        r[n] = in[2 * PQXMSS_NODE_LANES * i + PQXMSS_NODE_LANES + n];
    }
    xmss_node(k, level, first + i, l, r, o);
    for (int n = 0; n < PQXMSS_NODE_LANES; n++) out[PQXMSS_NODE_LANES * i + n] = o[n];
}
