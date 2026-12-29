/*
 * Zero-dependency SIMD/GFNI hot-path accelerator for Wuthering Waves Client.log.
 *
 * Client.log obfuscation is a stateless 1-to-1 bijection AND a GF(2)^8 affine map:
 *   decode(x) = x ^ ((x & 1) ? 0xA5 : 0xEF)  == VGF2P8AFFINEQB(x, 0x0103040910204180, 0xEF)
 *   encode(y) = y ^ ((y & 1) ? 0xEF : 0xA5)  == VGF2P8AFFINEQB(y, 0x0103040910204180, 0xA5)
 *
 * Designed for Intel Core Ultra 9 285K (Arrow Lake: AVX2 + GFNI) with runtime CPUID
 * dispatch: GFNI -> AVX2 -> scalar. Zero heap allocations on the per-chunk hot path.
 */
#include <stdint.h>
#include <stddef.h>
#include <stdlib.h>
#include <string.h>

#ifdef _MSC_VER
#include <intrin.h>
#include <immintrin.h>
#define GL_EXPORT __declspec(dllexport)
#define GL_NOINLINE __declspec(noinline)
#else
#include <x86intrin.h>
#define GL_EXPORT __attribute__((visibility("default")))
#define GL_NOINLINE __attribute__((noinline))
#endif

#define GL_FEAT_AVX2 1
#define GL_FEAT_GFNI 2

#define GL_MODE_AUTO   0
#define GL_MODE_SCALAR 1
#define GL_MODE_AVX2   2
#define GL_MODE_GFNI   3

#define GL_ERR_INVALID  (-1)
#define GL_ERR_OVERFLOW (-2)

#define GL_MAX_NEEDLES 64
#define GL_MAX_NEEDLE_BYTES 256
#define GL_AFFINE_MATRIX 0x0103040910204180ULL

/* ABI 2 requires a baseline-safe dispatcher and a bounded matcher blob. */
GL_EXPORT int gl_abi_version(void) {
    return 2;
}

static long g_cached_features = -1;

static int detect_cpu_features(void) {
    int feats = 0;
#if defined(_MSC_VER) && (defined(_M_X64) || defined(_M_IX86))
    int regs[4] = {0, 0, 0, 0};
    __cpuid(regs, 0);
    int max_leaf = regs[0];
    if (max_leaf >= 7) {
        __cpuid(regs, 1);
        const int avx_osxsave = (1 << 27) | (1 << 28);
        if ((regs[2] & avx_osxsave) == avx_osxsave) {
            unsigned long long xcr0 = _xgetbv(0);
            if ((xcr0 & 6ULL) == 6ULL) {
                __cpuidex(regs, 7, 0);
                if (regs[1] & (1 << 5)) {
                    feats |= GL_FEAT_AVX2;
                }
                if ((feats & GL_FEAT_AVX2) && (regs[2] & (1 << 8))) {
                    feats |= GL_FEAT_GFNI;
                }
            }
        }
    }
#endif
    return feats;
}

GL_EXPORT int gl_cpu_features(void) {
    long feats = _InterlockedCompareExchange(&g_cached_features, -1, -1);
    if (feats < 0) {
        feats = detect_cpu_features();
        _InterlockedCompareExchange(&g_cached_features, feats, -1);
    }
    return (int)feats;
}

static inline uint8_t dec_byte(uint8_t b) {
    return (uint8_t)(b ^ ((b & 1u) ? 0xA5u : 0xEFu));
}

static inline uint8_t enc_byte(uint8_t b) {
    return (uint8_t)(b ^ ((b & 1u) ? 0xEFu : 0xA5u));
}

static void decrypt_scalar(uint8_t *dst, const uint8_t *src, size_t len) {
    for (size_t i = 0; i < len; ++i) {
        dst[i] = dec_byte(src[i]);
    }
}

static void encrypt_scalar(uint8_t *dst, const uint8_t *src, size_t len) {
    for (size_t i = 0; i < len; ++i) {
        dst[i] = enc_byte(src[i]);
    }
}

static GL_NOINLINE void decrypt_avx2(uint8_t *dst, const uint8_t *src, size_t len) {
    const __m256i k_even = _mm256_set1_epi8((char)(0xEF - 256));
    const __m256i k_odd  = _mm256_set1_epi8((char)(0xA5 - 256));
    size_t i = 0;
    for (; i + 128 <= len; i += 128) {
        __m256i v0 = _mm256_loadu_si256((const __m256i *)(src + i));
        __m256i v1 = _mm256_loadu_si256((const __m256i *)(src + i + 32));
        __m256i v2 = _mm256_loadu_si256((const __m256i *)(src + i + 64));
        __m256i v3 = _mm256_loadu_si256((const __m256i *)(src + i + 96));

        __m256i m0 = _mm256_slli_epi16(v0, 7);
        __m256i m1 = _mm256_slli_epi16(v1, 7);
        __m256i m2 = _mm256_slli_epi16(v2, 7);
        __m256i m3 = _mm256_slli_epi16(v3, 7);

        v0 = _mm256_xor_si256(v0, _mm256_blendv_epi8(k_even, k_odd, m0));
        v1 = _mm256_xor_si256(v1, _mm256_blendv_epi8(k_even, k_odd, m1));
        v2 = _mm256_xor_si256(v2, _mm256_blendv_epi8(k_even, k_odd, m2));
        v3 = _mm256_xor_si256(v3, _mm256_blendv_epi8(k_even, k_odd, m3));

        _mm256_storeu_si256((__m256i *)(dst + i), v0);
        _mm256_storeu_si256((__m256i *)(dst + i + 32), v1);
        _mm256_storeu_si256((__m256i *)(dst + i + 64), v2);
        _mm256_storeu_si256((__m256i *)(dst + i + 96), v3);
    }
    for (; i + 32 <= len; i += 32) {
        __m256i v = _mm256_loadu_si256((const __m256i *)(src + i));
        __m256i m = _mm256_slli_epi16(v, 7);
        v = _mm256_xor_si256(v, _mm256_blendv_epi8(k_even, k_odd, m));
        _mm256_storeu_si256((__m256i *)(dst + i), v);
    }
    for (; i < len; ++i) {
        dst[i] = dec_byte(src[i]);
    }
}

static GL_NOINLINE void decrypt_gfni(uint8_t *dst, const uint8_t *src, size_t len) {
    const __m256i mat = _mm256_set1_epi64x((long long)GL_AFFINE_MATRIX);
    size_t i = 0;
    for (; i + 128 <= len; i += 128) {
        __m256i v0 = _mm256_loadu_si256((const __m256i *)(src + i));
        __m256i v1 = _mm256_loadu_si256((const __m256i *)(src + i + 32));
        __m256i v2 = _mm256_loadu_si256((const __m256i *)(src + i + 64));
        __m256i v3 = _mm256_loadu_si256((const __m256i *)(src + i + 96));

        _mm256_storeu_si256((__m256i *)(dst + i),      _mm256_gf2p8affine_epi64_epi8(v0, mat, 0xEF));
        _mm256_storeu_si256((__m256i *)(dst + i + 32), _mm256_gf2p8affine_epi64_epi8(v1, mat, 0xEF));
        _mm256_storeu_si256((__m256i *)(dst + i + 64), _mm256_gf2p8affine_epi64_epi8(v2, mat, 0xEF));
        _mm256_storeu_si256((__m256i *)(dst + i + 96), _mm256_gf2p8affine_epi64_epi8(v3, mat, 0xEF));
    }
    for (; i + 32 <= len; i += 32) {
        __m256i v = _mm256_loadu_si256((const __m256i *)(src + i));
        _mm256_storeu_si256((__m256i *)(dst + i), _mm256_gf2p8affine_epi64_epi8(v, mat, 0xEF));
    }
    for (; i < len; ++i) {
        dst[i] = dec_byte(src[i]);
    }
}

static GL_NOINLINE void encrypt_gfni(uint8_t *dst, const uint8_t *src, size_t len) {
    const __m256i mat = _mm256_set1_epi64x((long long)GL_AFFINE_MATRIX);
    size_t i = 0;
    for (; i + 32 <= len; i += 32) {
        __m256i v = _mm256_loadu_si256((const __m256i *)(src + i));
        _mm256_storeu_si256((__m256i *)(dst + i), _mm256_gf2p8affine_epi64_epi8(v, mat, 0xA5));
    }
    for (; i < len; ++i) {
        dst[i] = enc_byte(src[i]);
    }
}

GL_EXPORT void gl_decrypt_buffer_mode(uint8_t *dst, const uint8_t *src, size_t len, int mode) {
    if (!dst || !src || len == 0) {
        return;
    }
    int feats = gl_cpu_features();
    if (mode == GL_MODE_SCALAR) {
        decrypt_scalar(dst, src, len);
    } else if (mode == GL_MODE_AVX2 && (feats & GL_FEAT_AVX2)) {
        decrypt_avx2(dst, src, len);
    } else if (mode == GL_MODE_GFNI && (feats & (GL_FEAT_AVX2 | GL_FEAT_GFNI)) == (GL_FEAT_AVX2 | GL_FEAT_GFNI)) {
        decrypt_gfni(dst, src, len);
    } else if ((feats & (GL_FEAT_AVX2 | GL_FEAT_GFNI)) == (GL_FEAT_AVX2 | GL_FEAT_GFNI)) {
        decrypt_gfni(dst, src, len);
    } else if (feats & GL_FEAT_AVX2) {
        decrypt_avx2(dst, src, len);
    } else {
        decrypt_scalar(dst, src, len);
    }
}

GL_EXPORT void gl_decrypt_buffer(uint8_t *dst, const uint8_t *src, size_t len) {
    gl_decrypt_buffer_mode(dst, src, len, GL_MODE_AUTO);
}

GL_EXPORT void gl_encrypt_buffer(uint8_t *dst, const uint8_t *src, size_t len) {
    if (!dst || !src || len == 0) {
        return;
    }
    int feats = gl_cpu_features();
    if ((feats & (GL_FEAT_AVX2 | GL_FEAT_GFNI)) == (GL_FEAT_AVX2 | GL_FEAT_GFNI)) {
        encrypt_gfni(dst, src, len);
    } else {
        encrypt_scalar(dst, src, len);
    }
}

/* ---------- Reverse SIMD needle search (for Gacha link lookup on mmap) ---------- */

static GL_NOINLINE int64_t rfind_avx2(const uint8_t *buf, size_t len,
                                      const uint8_t *needle, size_t nlen) {
    const __m256i first = _mm256_set1_epi8((char)needle[0]);
    const __m256i last  = _mm256_set1_epi8((char)needle[nlen - 1]);
    size_t max_pos = len - nlen;
    size_t pos = max_pos + 1;

    while (pos >= 32) {
        pos -= 32;
        __m256i v0 = _mm256_loadu_si256((const __m256i *)(buf + pos));
        __m256i v1 = _mm256_loadu_si256((const __m256i *)(buf + pos + nlen - 1));
        uint32_t mask = (uint32_t)_mm256_movemask_epi8(
            _mm256_and_si256(_mm256_cmpeq_epi8(v0, first), _mm256_cmpeq_epi8(v1, last)));
        while (mask) {
            unsigned long bit = 0;
            _BitScanReverse(&bit, mask);
            size_t cand = pos + (size_t)bit;
            if (nlen <= 2 || memcmp(buf + cand + 1, needle + 1, nlen - 2) == 0) {
                return (int64_t)cand;
            }
            mask &= ~(1u << bit);
        }
    }
    while (pos > 0) {
        --pos;
        if (buf[pos] == needle[0] && buf[pos + nlen - 1] == needle[nlen - 1]) {
            if (nlen <= 2 || memcmp(buf + pos + 1, needle + 1, nlen - 2) == 0) {
                return (int64_t)pos;
            }
        }
    }
    return -1;
}

GL_EXPORT int64_t gl_rfind_needle(const uint8_t *buf, size_t len,
                                  const uint8_t *needle, size_t nlen) {
    if (!buf || !needle || nlen == 0 || len < nlen) {
        return -1;
    }
    if (nlen == 1) {
        uint8_t b = needle[0];
        for (size_t i = len; i > 0; --i) {
            if (buf[i - 1] == b) {
                return (int64_t)(i - 1);
            }
        }
        return -1;
    }
    if ((gl_cpu_features() & GL_FEAT_AVX2) && len - nlen >= 32) {
        return rfind_avx2(buf, len, needle, nlen);
    }
    for (size_t pos = len - nlen + 1; pos > 0; --pos) {
        size_t p = pos - 1;
        if (buf[p] == needle[0] && buf[p + nlen - 1] == needle[nlen - 1]) {
            if (nlen <= 2 || memcmp(buf + p + 1, needle + 1, nlen - 2) == 0) {
                return (int64_t)p;
            }
        }
    }
    return -1;
}

/* ---------- Compiled ciphertext-space multi-pattern Teddy matcher ---------- */

typedef struct gl_matcher {
    int is_xor;
    int n_needles;
    int use_teddy;
    uint8_t nl_byte;
    uint8_t csharp[4];
    uint8_t needles[GL_MAX_NEEDLES][GL_MAX_NEEDLE_BYTES];
    uint32_t lens[GL_MAX_NEEDLES];
    uint32_t anchor[GL_MAX_NEEDLES];
    uint8_t bucket_count[8];
    uint8_t bucket_ids[8][GL_MAX_NEEDLES];
    uint8_t lo[4][16];
    uint8_t hi[4][16];
} gl_matcher_t;

static uint32_t choose_best_anchor(const uint8_t *needle, uint32_t nlen) {
    /* Pick the 4-byte window with maximum byte diversity / non-UTF8-lead spread. */
    if (nlen <= 4) {
        return 0;
    }
    uint32_t best_a = 0;
    int best_score = -1;
    for (uint32_t a = 0; a + 4 <= nlen; ++a) {
        int score = 0;
        for (uint32_t j = 0; j < 4; ++j) {
            uint8_t b = needle[a + j];
            uint8_t hi = (uint8_t)(b >> 4);
            /* Prefer bytes outside common UTF-8 lead nibble band when encoded/plain. */
            score += (hi != 0x0E && hi != 0x00 && hi != 0x08) ? 2 : 1;
            for (uint32_t k = 0; k < j; ++k) {
                if (needle[a + k] != b) {
                    score += 1;
                }
            }
        }
        if (score > best_score) {
            best_score = score;
            best_a = a;
        }
    }
    return best_a;
}

GL_EXPORT gl_matcher_t *gl_matcher_create_v2(const uint8_t *blob,
                                             size_t blob_len,
                                             const uint32_t *offs,
                                             const uint32_t *lens,
                                             int n_needles,
                                             int is_xor) {
    if (!blob || !offs || !lens || n_needles <= 0 || n_needles > GL_MAX_NEEDLES) {
        return NULL;
    }
    gl_matcher_t *m = (gl_matcher_t *)calloc(1, sizeof(gl_matcher_t));
    if (!m) {
        return NULL;
    }
    m->is_xor = is_xor ? 1 : 0;
    m->n_needles = n_needles;
    m->use_teddy = 1;
    m->nl_byte = is_xor ? enc_byte('\n') : (uint8_t)'\n';
    const uint8_t cs_plain[4] = {'[', 'C', '#', ']'};
    for (int i = 0; i < 4; ++i) {
        m->csharp[i] = is_xor ? enc_byte(cs_plain[i]) : cs_plain[i];
    }

    for (int k = 0; k < n_needles; ++k) {
        uint32_t nlen = lens[k];
        if (nlen == 0 || nlen > GL_MAX_NEEDLE_BYTES ||
            offs[k] > blob_len || nlen > blob_len - offs[k]) {
            free(m);
            return NULL;
        }
        m->lens[k] = nlen;
        const uint8_t *src = blob + offs[k];
        if (is_xor) {
            for (uint32_t j = 0; j < nlen; ++j) {
                m->needles[k][j] = enc_byte(src[j]);
            }
        } else {
            memcpy(m->needles[k], src, nlen);
        }
        if (nlen < 4) {
            m->use_teddy = 0;
        } else {
            uint32_t a = choose_best_anchor(m->needles[k], nlen);
            m->anchor[k] = a;
            int bucket = k & 7;
            uint8_t bit = (uint8_t)(1u << bucket);
            m->bucket_ids[bucket][m->bucket_count[bucket]++] = (uint8_t)k;
            for (int pos = 0; pos < 4; ++pos) {
                uint8_t b = m->needles[k][a + (uint32_t)pos];
                m->lo[pos][b & 0x0Fu] |= bit;
                m->hi[pos][(b >> 4) & 0x0Fu] |= bit;
            }
        }
    }
    return m;
}

GL_EXPORT void gl_matcher_free(gl_matcher_t *m) {
    free(m);
}

static inline int cmp_bytes(const uint8_t *a, size_t alen, const uint8_t *b, size_t blen) {
    size_t n = alen < blen ? alen : blen;
    int r = n ? memcmp(a, b, n) : 0;
    if (r != 0) {
        return r;
    }
    if (alen < blen) return -1;
    if (alen > blen) return 1;
    return 0;
}

static inline int contains_4bytes(const uint8_t *buf, size_t len, const uint8_t pat[4]) {
    if (len < 4) {
        return 0;
    }
    uint32_t target;
    memcpy(&target, pat, 4);
    for (size_t i = 0; i + 4 <= len; ++i) {
        if (buf[i] == pat[0]) {
            uint32_t cur;
            memcpy(&cur, buf + i, 4);
            if (cur == target) {
                return 1;
            }
        }
    }
    return 0;
}

static inline unsigned pair_at(const uint8_t *s) {
    return (unsigned)(s[0] - '0') * 10 + (unsigned)(s[1] - '0');
}

/* A malformed header must not advance the reader past the requested window. */
static inline int valid_stamp(const uint8_t *s) {
    static const uint8_t days[] = {0,31,28,31,30,31,30,31,31,30,31,30,31};
    static const char pattern[] = "0000.00.00-00.00.00:000";
    for (int i = 0; i < 23; ++i) {
        if (pattern[i] == '0' ? (unsigned)(s[i] - '0') > 9 : s[i] != pattern[i]) {
            return 0;
        }
    }
    unsigned year = pair_at(s) * 100 + pair_at(s + 2);
    unsigned month = pair_at(s + 5), day = pair_at(s + 8);
    if (year < 1970 || !month || month > 12 || !day ||
        pair_at(s + 11) > 23 || pair_at(s + 14) > 59 || pair_at(s + 17) > 59) {
        return 0;
    }
    unsigned leap = month == 2 && year % 4 == 0 && (year % 100 != 0 || year % 400 == 0);
    return day <= days[month] + leap;
}

static inline int decode_header_stamp(const uint8_t *line, size_t len, int is_xor, uint8_t stamp_out[23]) {
    if (len < 26) {
        return 0;
    }
    uint8_t b0 = is_xor ? dec_byte(line[0]) : line[0];
    uint8_t b24 = is_xor ? dec_byte(line[24]) : line[24];
    if (b0 != '[' || b24 != ']') {
        return 0;
    }
    if (is_xor) {
        for (int i = 0; i < 23; ++i) {
            stamp_out[i] = dec_byte(line[1 + i]);
        }
    } else {
        memcpy(stamp_out, line + 1, 23);
    }
    return valid_stamp(stamp_out);
}

static void find_last_timestamp(const uint8_t *raw, size_t len, int is_xor, uint8_t nl_byte,
                                uint8_t out_last_stamp[23], int *out_has_last) {
    *out_has_last = 0;
    if (len < 26) {
        return;
    }
    size_t le = len;
    while (le > 0) {
        if (raw[le - 1] == nl_byte) {
            --le;
            continue;
        }
        size_t ls = le;
        while (ls > 0 && raw[ls - 1] != nl_byte) {
            --ls;
        }
        if (decode_header_stamp(raw + ls, le - ls, is_xor, out_last_stamp)) {
            *out_has_last = 1;
            return;
        }
        le = ls;
    }
}

static int emit_candidate_line(const gl_matcher_t *m,
                               const uint8_t *raw,
                               size_t len,
                               size_t hit_pos,
                               size_t min_line_start,
                               int require_csharp,
                               const uint8_t *start_ts, size_t start_len,
                               const uint8_t *end_ts, size_t end_len,
                               uint8_t *out_buf, size_t out_cap,
                               size_t *out_written, int32_t *out_lines,
                               size_t *next_cursor) {
    /* Locate enclosing line [ls, le) in ciphertext/raw space. */
    size_t ls = hit_pos;
    while (ls > min_line_start && raw[ls - 1] != m->nl_byte) {
        --ls;
    }
    const uint8_t *nl_ptr = (const uint8_t *)memchr(raw + hit_pos, m->nl_byte, len - hit_pos);
    size_t le = nl_ptr ? (size_t)(nl_ptr - raw) : len;
    *next_cursor = nl_ptr ? (le + 1) : len;

    size_t line_len = le - ls;
    if (line_len < 26) {
        return 0;
    }
    uint8_t stamp[23];
    if (!decode_header_stamp(raw + ls, line_len, m->is_xor, stamp)) {
        return 0;
    }
    if (start_len > 0 && cmp_bytes(stamp, 23, start_ts, start_len) < 0) {
        return 0;
    }
    if (end_len > 0 && cmp_bytes(stamp, 23, end_ts, end_len) > 0) {
        return 0;
    }
    if (require_csharp && !contains_4bytes(raw + ls, line_len, m->csharp)) {
        return 0;
    }

    /* Strip trailing CR (0x0D in plaintext) before emitting. */
    size_t emit_len = line_len;
    uint8_t last_plain = m->is_xor ? dec_byte(raw[ls + emit_len - 1]) : raw[ls + emit_len - 1];
    if (last_plain == '\r') {
        --emit_len;
    }

    if (*out_written >= out_cap || emit_len >= out_cap - *out_written) {
        return GL_ERR_OVERFLOW;
    }
    size_t need = (*out_written) + emit_len + 1;
    if (m->is_xor) {
        gl_decrypt_buffer(out_buf + (*out_written), raw + ls, emit_len);
    } else {
        memcpy(out_buf + (*out_written), raw + ls, emit_len);
    }
    out_buf[*out_written + emit_len] = '\n';
    *out_written = need;
    (*out_lines)++;
    return 0;
}

static int verify_bucket_hit(const gl_matcher_t *m, const uint8_t *raw, size_t len,
                             size_t pos, uint8_t mask_bits) {
    while (mask_bits) {
        unsigned long b = 0;
        _BitScanForward(&b, (unsigned long)mask_bits);
        mask_bits &= (uint8_t)(mask_bits - 1);
        int cnt = m->bucket_count[b];
        for (int idx = 0; idx < cnt; ++idx) {
            int k = m->bucket_ids[b][idx];
            size_t a = m->anchor[k];
            uint32_t nlen = m->lens[k];
            if (pos >= a && pos - a + nlen <= len) {
                if (memcmp(raw + pos - a, m->needles[k], nlen) == 0) {
                    return 1;
                }
            }
        }
    }
    return 0;
}

static GL_NOINLINE int filter_chunk_avx2_teddy(const gl_matcher_t *m,
                                               const uint8_t *raw, size_t len,
                                               int require_csharp,
                                               const uint8_t *start_ts, size_t start_len,
                                               const uint8_t *end_ts, size_t end_len,
                                               uint8_t *out_buf, size_t out_cap,
                                               size_t *out_written, int32_t *out_lines) {
    const __m256i nibble = _mm256_set1_epi8(0x0F);
    const __m256i lo0 = _mm256_broadcastsi128_si256(_mm_loadu_si128((const __m128i *)m->lo[0]));
    const __m256i hi0 = _mm256_broadcastsi128_si256(_mm_loadu_si128((const __m128i *)m->hi[0]));
    const __m256i lo1 = _mm256_broadcastsi128_si256(_mm_loadu_si128((const __m128i *)m->lo[1]));
    const __m256i hi1 = _mm256_broadcastsi128_si256(_mm_loadu_si128((const __m128i *)m->hi[1]));
    const __m256i lo2 = _mm256_broadcastsi128_si256(_mm_loadu_si128((const __m128i *)m->lo[2]));
    const __m256i hi2 = _mm256_broadcastsi128_si256(_mm_loadu_si128((const __m128i *)m->hi[2]));
    const __m256i lo3 = _mm256_broadcastsi128_si256(_mm_loadu_si128((const __m128i *)m->lo[3]));
    const __m256i hi3 = _mm256_broadcastsi128_si256(_mm_loadu_si128((const __m128i *)m->hi[3]));

    size_t i = 0;
    size_t min_line_start = 0;
    uint8_t cand_bytes[32];

    while (i + 35 <= len) {
        __m256i v0 = _mm256_loadu_si256((const __m256i *)(raw + i));
        __m256i v1 = _mm256_loadu_si256((const __m256i *)(raw + i + 1));
        __m256i v2 = _mm256_loadu_si256((const __m256i *)(raw + i + 2));
        __m256i v3 = _mm256_loadu_si256((const __m256i *)(raw + i + 3));

        __m256i m0 = _mm256_and_si256(
            _mm256_shuffle_epi8(lo0, _mm256_and_si256(v0, nibble)),
            _mm256_shuffle_epi8(hi0, _mm256_and_si256(_mm256_srli_epi16(v0, 4), nibble)));
        __m256i m1 = _mm256_and_si256(
            _mm256_shuffle_epi8(lo1, _mm256_and_si256(v1, nibble)),
            _mm256_shuffle_epi8(hi1, _mm256_and_si256(_mm256_srli_epi16(v1, 4), nibble)));
        __m256i m2 = _mm256_and_si256(
            _mm256_shuffle_epi8(lo2, _mm256_and_si256(v2, nibble)),
            _mm256_shuffle_epi8(hi2, _mm256_and_si256(_mm256_srli_epi16(v2, 4), nibble)));
        __m256i m3 = _mm256_and_si256(
            _mm256_shuffle_epi8(lo3, _mm256_and_si256(v3, nibble)),
            _mm256_shuffle_epi8(hi3, _mm256_and_si256(_mm256_srli_epi16(v3, 4), nibble)));

        __m256i hit = _mm256_and_si256(_mm256_and_si256(m0, m1), _mm256_and_si256(m2, m3));
        if (_mm256_testz_si256(hit, hit)) {
            i += 32;
            continue;
        }

        /* Rare candidate lane(s): inspect only non-zero lanes in order. */
        _mm256_storeu_si256((__m256i *)cand_bytes, hit);
        uint32_t nz = ~(uint32_t)_mm256_movemask_epi8(
            _mm256_cmpeq_epi8(hit, _mm256_setzero_si256()));
        int jumped = 0;
        while (nz) {
            unsigned long lane = 0;
            _BitScanForward(&lane, nz);
            nz &= (nz - 1);
            size_t pos = i + (size_t)lane;
            if (verify_bucket_hit(m, raw, len, pos, cand_bytes[lane])) {
                size_t next_cur = 0;
                int rc = emit_candidate_line(m, raw, len, pos, min_line_start, require_csharp,
                                             start_ts, start_len, end_ts, end_len,
                                             out_buf, out_cap, out_written, out_lines, &next_cur);
                if (rc != 0) {
                    return rc;
                }
                i = next_cur;
                min_line_start = next_cur;
                jumped = 1;
                break;
            }
        }
        if (!jumped) {
            i += 32;
        }
    }

    /* Scalar tail for the last <35 bytes. */
    while (i + 4 <= len) {
        uint8_t b0 = raw[i], b1 = raw[i + 1], b2 = raw[i + 2], b3 = raw[i + 3];
        uint8_t mask = (uint8_t)((m->lo[0][b0 & 0x0Fu] & m->hi[0][b0 >> 4]) &
                                 (m->lo[1][b1 & 0x0Fu] & m->hi[1][b1 >> 4]) &
                                 (m->lo[2][b2 & 0x0Fu] & m->hi[2][b2 >> 4]) &
                                 (m->lo[3][b3 & 0x0Fu] & m->hi[3][b3 >> 4]));
        if (mask && verify_bucket_hit(m, raw, len, i, mask)) {
            size_t next_cur = 0;
            int rc = emit_candidate_line(m, raw, len, i, min_line_start, require_csharp,
                                         start_ts, start_len, end_ts, end_len,
                                         out_buf, out_cap, out_written, out_lines, &next_cur);
            if (rc != 0) {
                return rc;
            }
            i = next_cur;
            min_line_start = next_cur;
            continue;
        }
        ++i;
    }
    return 0;
}

static int filter_chunk_scalar(const gl_matcher_t *m,
                               const uint8_t *raw, size_t len,
                               int require_csharp,
                               const uint8_t *start_ts, size_t start_len,
                               const uint8_t *end_ts, size_t end_len,
                               uint8_t *out_buf, size_t out_cap,
                               size_t *out_written, int32_t *out_lines) {
    size_t i = 0;
    size_t min_line_start = 0;
    while (i < len) {
        int matched = 0;
        for (int k = 0; k < m->n_needles; ++k) {
            uint32_t nlen = m->lens[k];
            if (i + nlen <= len && raw[i] == m->needles[k][0] &&
                memcmp(raw + i, m->needles[k], nlen) == 0) {
                matched = 1;
                break;
            }
        }
        if (matched) {
            size_t next_cur = 0;
            int rc = emit_candidate_line(m, raw, len, i, min_line_start, require_csharp,
                                         start_ts, start_len, end_ts, end_len,
                                         out_buf, out_cap, out_written, out_lines, &next_cur);
            if (rc != 0) {
                return rc;
            }
            i = next_cur;
            min_line_start = next_cur;
        } else {
            ++i;
        }
    }
    return 0;
}

GL_EXPORT int32_t gl_filter_chunk(const gl_matcher_t *m,
                                  const uint8_t *raw, size_t len,
                                  int require_csharp,
                                  const uint8_t *start_ts, size_t start_len,
                                  const uint8_t *end_ts, size_t end_len,
                                  uint8_t *out_buf, size_t out_cap,
                                  size_t *out_written,
                                  uint8_t out_last_stamp[23],
                                  int32_t *out_has_last) {
    if (!m || !out_written || !out_last_stamp || !out_has_last ||
        (!out_buf && out_cap) || (!start_ts && start_len) || (!end_ts && end_len)) {
        return GL_ERR_INVALID;
    }
    *out_written = 0;
    *out_has_last = 0;
    if (!raw || len == 0) {
        return 0;
    }

    find_last_timestamp(raw, len, m->is_xor, m->nl_byte, out_last_stamp, out_has_last);

    int32_t lines = 0;
    int rc;
    if (m->use_teddy && (gl_cpu_features() & GL_FEAT_AVX2)) {
        rc = filter_chunk_avx2_teddy(m, raw, len, require_csharp,
                                     start_ts, start_len, end_ts, end_len,
                                     out_buf, out_cap, out_written, &lines);
    } else {
        rc = filter_chunk_scalar(m, raw, len, require_csharp,
                                 start_ts, start_len, end_ts, end_len,
                                 out_buf, out_cap, out_written, &lines);
    }
    return (rc < 0) ? rc : lines;
}
