#include "bind_crypto.h"
#include <mbedtls/hkdf.h>
#include <mbedtls/gcm.h>
#include <mbedtls/md.h>
#include <mbedtls/base64.h>

static const char HEXD[] = "0123456789abcdef";

bool bindBase64Decode(const char *b64, uint8_t *out, size_t outMax, size_t *outLen) {
  if (!b64 || !out || !outLen) return false;
  size_t inLen = strlen(b64);
  if (inLen == 0) return false;
  size_t n = 0;
  int rc = mbedtls_base64_decode(out, outMax, &n, (const unsigned char *)b64, inLen);
  if (rc != 0) return false;
  *outLen = n;
  return true;
}

void bindHexEncode(const uint8_t *data, size_t len, char *out, size_t outLen) {
  size_t o = 0;
  if (outLen == 0) return;
  for (size_t i = 0; i < len && o + 2 < outLen; i++) {
    out[o++] = HEXD[(data[i] >> 4) & 0x0F];
    out[o++] = HEXD[data[i] & 0x0F];
  }
  out[o] = 0;
}

static int hexVal(char c) {
  if (c >= '0' && c <= '9') return c - '0';
  if (c >= 'a' && c <= 'f') return c - 'a' + 10;
  if (c >= 'A' && c <= 'F') return c - 'A' + 10;
  return -1;
}

size_t bindHexDecode(const char *hex, uint8_t *out, size_t outMax) {
  if (!hex) return 0;
  size_t n = strlen(hex);
  if (n % 2 != 0 || n / 2 > outMax) return 0;
  for (size_t i = 0; i < n / 2; i++) {
    int hi = hexVal(hex[i * 2]), lo = hexVal(hex[i * 2 + 1]);
    if (hi < 0 || lo < 0) return 0;
    out[i] = (uint8_t)((hi << 4) | lo);
  }
  return n / 2;
}

static bool hmacSha256(const uint8_t *key, size_t keyLen, const uint8_t *msg, size_t msgLen, uint8_t out[32]) {
  const mbedtls_md_info_t *md = mbedtls_md_info_from_type(MBEDTLS_MD_SHA256);
  if (!md) return false;
  return mbedtls_md_hmac(md, key, keyLen, msg, msgLen, out) == 0;
}

bool bindHmacHex(const char *bindToken, const char *deviceId, const char *owner, const char *nonce, char *outHex, size_t outLen) {
  if (!bindToken || !deviceId || !owner || !nonce || outLen < 65) return false;
  char msg[160];
  snprintf(msg, sizeof(msg), "%s|%s|%s", deviceId, owner, nonce);
  uint8_t mac[32];
  if (!hmacSha256((const uint8_t *)bindToken, strlen(bindToken), (const uint8_t *)msg, strlen(msg), mac)) return false;
  bindHexEncode(mac, 32, outHex, outLen);
  return true;
}

// HKDF-SHA256 (RFC 5869): only 32 bytes of output needed -> single expand block.
bool bindDeriveKey(const char *bindToken, const char *deviceId, uint8_t outKey[32]) {
  const mbedtls_md_info_t *md = mbedtls_md_info_from_type(MBEDTLS_MD_SHA256);
  if (!md || !bindToken || !deviceId) return false;
  const uint8_t *salt = (const uint8_t *)deviceId;
  size_t saltLen = strlen(deviceId);
  const uint8_t *ikm = (const uint8_t *)bindToken;
  size_t ikmLen = strlen(bindToken);
  // Extract: PRK = HMAC-SHA256(salt, ikm)
  uint8_t prk[32];
  if (!hmacSha256(salt, saltLen, ikm, ikmLen, prk)) return false;
  // Expand: T(1) = HMAC-SHA256(PRK, info || 0x01)
  const char *info = "aurora-pair-ack-v1";
  uint8_t exp[64];
  size_t il = strlen(info);
  memcpy(exp, info, il);
  exp[il] = 0x01;
  if (!hmacSha256(prk, 32, exp, il + 1, outKey)) return false;
  memset(prk, 0, sizeof(prk));
  memset(exp, 0, sizeof(exp));
  return true;
}

bool bindAesGcmDecrypt(const uint8_t key[32], const uint8_t *iv, size_t ivLen,
                       const uint8_t *ct, size_t ctLen, const uint8_t *tag, size_t tagLen,
                       const char *aad, uint8_t *out, size_t outMax, size_t *outLen) {
  mbedtls_gcm_context gcm;
  mbedtls_gcm_init(&gcm);
  bool ok = false;
  if (mbedtls_gcm_setkey(&gcm, MBEDTLS_CIPHER_ID_AES, key, 256) == 0) {
    int rc = mbedtls_gcm_auth_decrypt(&gcm, ctLen, iv, ivLen, (const uint8_t *)aad, aad ? strlen(aad) : 0,
                                      tag, tagLen, ct, out);
    if (rc == 0) {
      *outLen = ctLen;
      ok = (ctLen <= outMax);
    }
  }
  mbedtls_gcm_free(&gcm);
  return ok;
}
