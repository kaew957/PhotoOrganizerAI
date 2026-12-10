package com.kaew957.photoorganizerai;

import java.nio.charset.StandardCharsets;

/**
 * Self-contained QR Code (Byte mode, ECC Level L, Versions 1..6) SVG generator.
 * Allows iPhone, iPad, Android phones, tablets, PC, and Mac to scan the phone's
 * Wi-Fi/Tailscale URL directly offline without any external libraries.
 */
public class QrSvg {

    // Total data codewords & ECC codewords per block for Versions 1..6 at ECC Level L (single block for v1..5, 2 blocks for v6)
    private static final int[] DATA_BYTES = {0, 19, 34, 55, 80, 108, 136};
    private static final int[] ECC_PER_BLOCK = {0, 7, 10, 15, 20, 26, 18};
    private static final int[] NUM_BLOCKS = {0, 1, 1, 1, 1, 1, 2};
    private static final int[][] ALIGN_POS = {
        {}, {}, {6, 18}, {6, 22}, {6, 26}, {6, 30}, {6, 34}
    };

    private static final int[] GF_EXP = new int[512];
    private static final int[] GF_LOG = new int[256];

    static {
        int x = 1;
        for (int i = 0; i < 255; i++) {
            GF_EXP[i] = x;
            GF_LOG[x] = i;
            x <<= 1;
            if ((x & 0x100) != 0) x ^= 0x11D;
        }
        for (int i = 255; i < 512; i++) GF_EXP[i] = GF_EXP[i - 255];
    }

    private static int gfMul(int a, int b) {
        if (a == 0 || b == 0) return 0;
        return GF_EXP[GF_LOG[a] + GF_LOG[b]];
    }

    private static int[] rsGenerator(int degree) {
        int[] poly = new int[]{1};
        for (int i = 0; i < degree; i++) {
            int[] next = new int[poly.length + 1];
            int factor = GF_EXP[i];
            for (int j = 0; j < poly.length; j++) {
                next[j] ^= poly[j];
                next[j + 1] ^= gfMul(poly[j], factor);
            }
            poly = next;
        }
        return poly;
    }

    private static byte[] rsRemainder(byte[] data, int eccLen) {
        int[] gen = rsGenerator(eccLen);
        int[] rem = new int[eccLen];
        for (byte b : data) {
            int factor = (b & 0xFF) ^ rem[0];
            System.arraycopy(rem, 1, rem, 0, eccLen - 1);
            rem[eccLen - 1] = 0;
            for (int j = 0; j < eccLen; j++) {
                rem[j] ^= gfMul(gen[j + 1], factor);
            }
        }
        byte[] out = new byte[eccLen];
        for (int i = 0; i < eccLen; i++) out[i] = (byte) rem[i];
        return out;
    }

    public static boolean[][] encode(String text) {
        byte[] payload = text.getBytes(StandardCharsets.UTF_8);
        int ver = 1;
        while (ver <= 6 && payload.length + 2 > DATA_BYTES[ver]) ver++;
        if (ver > 6) {
            payload = java.util.Arrays.copyOf(payload, DATA_BYTES[6] - 2);
            ver = 6;
        }

        int totalData = DATA_BYTES[ver];
        int eccLen = ECC_PER_BLOCK[ver];
        int blocks = NUM_BLOCKS[ver];

        // Build bitstream: 0100 (Byte mode) + 8-bit length + payload + terminator + pad bytes
        byte[] data = new byte[totalData];
        int bitPos = 0;
        bitPos = appendBits(data, bitPos, 0x4, 4);
        bitPos = appendBits(data, bitPos, payload.length, 8);
        for (byte b : payload) bitPos = appendBits(data, bitPos, b & 0xFF, 8);
        int term = Math.min(4, totalData * 8 - bitPos);
        bitPos = appendBits(data, bitPos, 0, term);
        if ((bitPos & 7) != 0) bitPos += (8 - (bitPos & 7));
        int byteIdx = bitPos / 8;
        int padIdx = 0;
        int[] padBytes = {0xEC, 0x11};
        while (byteIdx < totalData) {
            data[byteIdx++] = (byte) padBytes[padIdx++ & 1];
        }

        // Split into blocks & compute Reed-Solomon ECC
        int blockSize = totalData / blocks;
        byte[][] dBlocks = new byte[blocks][blockSize];
        byte[][] eBlocks = new byte[blocks][eccLen];
        for (int b = 0; b < blocks; b++) {
            System.arraycopy(data, b * blockSize, dBlocks[b], 0, blockSize);
            eBlocks[b] = rsRemainder(dBlocks[b], eccLen);
        }

        byte[] codewords = new byte[totalData + blocks * eccLen];
        int cwPos = 0;
        for (int i = 0; i < blockSize; i++) {
            for (int b = 0; b < blocks; b++) codewords[cwPos++] = dBlocks[b][i];
        }
        for (int i = 0; i < eccLen; i++) {
            for (int b = 0; b < blocks; b++) codewords[cwPos++] = eBlocks[b][i];
        }

        int size = ver * 4 + 17;
        boolean[][] mod = new boolean[size][size];
        boolean[][] isFunc = new boolean[size][size];

        drawFinder(mod, isFunc, 0, 0);
        drawFinder(mod, isFunc, size - 7, 0);
        drawFinder(mod, isFunc, 0, size - 7);

        // Timing patterns
        for (int i = 8; i < size - 8; i++) {
            setFunc(mod, isFunc, i, 6, (i & 1) == 0);
            setFunc(mod, isFunc, 6, i, (i & 1) == 0);
        }

        // Alignment patterns (version >= 2)
        int[] ap = ALIGN_POS[ver];
        for (int r : ap) {
            for (int c : ap) {
                if ((r == 6 && c == 6) || (r == 6 && c == size - 7) || (r == size - 7 && c == 6)) continue;
                for (int dr = -2; dr <= 2; dr++) {
                    for (int dc = -2; dc <= 2; dc++) {
                        int d = Math.max(Math.abs(dr), Math.abs(dc));
                        setFunc(mod, isFunc, r + dr, c + dc, d != 1);
                    }
                }
            }
        }

        // Reserve format info areas & dark module
        for (int i = 0; i <= 8; i++) {
            if (i != 6) {
                setFunc(mod, isFunc, 8, i, false);
                setFunc(mod, isFunc, i, 8, false);
            }
        }
        for (int i = 0; i < 8; i++) {
            setFunc(mod, isFunc, 8, size - 1 - i, false);
            setFunc(mod, isFunc, size - 1 - i, 8, false);
        }
        setFunc(mod, isFunc, size - 8, 8, true);

        // Place data bits (zigzag upwards/downwards)
        int bitIdx = 0;
        int totalBits = codewords.length * 8;
        boolean upward = true;
        for (int right = size - 1; right >= 1; right -= 2) {
            if (right == 6) right = 5;
            for (int step = 0; step < size; step++) {
                int y = upward ? (size - 1 - step) : step;
                for (int dx = 0; dx < 2; dx++) {
                    int x = right - dx;
                    if (!isFunc[y][x]) {
                        boolean dark = false;
                        if (bitIdx < totalBits) {
                            dark = ((codewords[bitIdx >>> 3] >>> (7 - (bitIdx & 7))) & 1) != 0;
                            bitIdx++;
                        }
                        // Apply mask 0: (y + x) % 2 == 0
                        if (((y + x) & 1) == 0) dark = !dark;
                        mod[y][x] = dark;
                    }
                }
            }
            upward = !upward;
        }

        // Write format bits for ECC Level L (01) + Mask 0 (000) => 5-bit data 0b01000 => BCH + XOR 0x5412 = 0x77C4
        int fmt = 0x77C4;
        for (int i = 0; i <= 5; i++) setFmt(mod, 8, i, ((fmt >>> (14 - i)) & 1) != 0);
        setFmt(mod, 8, 7, ((fmt >>> 8) & 1) != 0);
        setFmt(mod, 8, 8, ((fmt >>> 7) & 1) != 0);
        setFmt(mod, 7, 8, ((fmt >>> 6) & 1) != 0);
        for (int i = 9; i < 15; i++) setFmt(mod, 14 - i, 8, ((fmt >>> (14 - i)) & 1) != 0);

        for (int i = 0; i < 8; i++) setFmt(mod, size - 1 - i, 8, ((fmt >>> (14 - i)) & 1) != 0);
        for (int i = 8; i < 15; i++) setFmt(mod, 8, size - 15 + i, ((fmt >>> (14 - i)) & 1) != 0);
        mod[size - 8][8] = true;

        return mod;
    }

    public static String toSvg(String text) {
        boolean[][] m = encode(text);
        int n = m.length;
        int border = 3;
        int total = n + border * 2;
        StringBuilder sb = new StringBuilder();
        sb.append("<svg xmlns=\"http://www.w3.org/2000/svg\" viewBox=\"0 0 ")
          .append(total).append(" ").append(total)
          .append("\" shape-rendering=\"crispEdges\">");
        sb.append("<rect width=\"100%\" height=\"100%\" fill=\"#ffffff\"/>");
        sb.append("<path fill=\"#0f172a\" d=\"");
        for (int y = 0; y < n; y++) {
            for (int x = 0; x < n; x++) {
                if (m[y][x]) {
                    sb.append("M").append(x + border).append(",").append(y + border).append("h1v1h-1z");
                }
            }
        }
        sb.append("\"/></svg>");
        return sb.toString();
    }

    private static int appendBits(byte[] buf, int bitPos, int val, int len) {
        for (int i = len - 1; i >= 0; i--) {
            if (((val >>> i) & 1) != 0) {
                buf[bitPos >>> 3] |= (byte) (1 << (7 - (bitPos & 7)));
            }
            bitPos++;
        }
        return bitPos;
    }

    private static void setFunc(boolean[][] mod, boolean[][] isFunc, int r, int c, boolean dark) {
        if (r >= 0 && r < mod.length && c >= 0 && c < mod.length) {
            mod[r][c] = dark;
            isFunc[r][c] = true;
        }
    }

    private static void setFmt(boolean[][] mod, int r, int c, boolean dark) {
        mod[r][c] = dark;
    }

    private static void drawFinder(boolean[][] mod, boolean[][] isFunc, int top, int left) {
        for (int r = -1; r <= 7; r++) {
            for (int c = -1; c <= 7; c++) {
                int rr = top + r, cc = left + c;
                if (rr < 0 || rr >= mod.length || cc < 0 || cc >= mod.length) continue;
                boolean dark = (r >= 0 && r <= 6 && c >= 0 && c <= 6) &&
                    (r == 0 || r == 6 || c == 0 || c == 6 || (r >= 2 && r <= 4 && c >= 2 && c <= 4));
                setFunc(mod, isFunc, rr, cc, dark);
            }
        }
    }
}
