#pragma once
// Account-binding crypto primitives (Step B), implemented with mbedtls 3.x
// bundled with ESP32 Arduino core 3.x:
//   - HMAC-SHA256 for the claim signature:  sig = HMAC-SHA256(bindToken, id|owner|nonce)
//   - HKDF-SHA256 to derive the pair-ack AES-256-GCM key from the bind token
//   - AES-256-GCM decrypt of the pair-ack {iv, ct, tag}
#include <Arduino.h>

// Base64-decode a NUL-terminated string into out (mbedtls). Returns false on invalid input / overflow.
bool bindBase64Decode(const char *b64, uint8_t *out, size_t outMax, size_t *outLen);
// Hex-encode 32 bytes into out (65 chars incl. NUL).
void bindHexEncode(const uint8_t *data, size_t len, char *out, size_t outLen);
// Decode hex string to bytes; returns number of bytes written or 0 on invalid input.
size_t bindHexDecode(const char *hex, uint8_t *out, size_t outMax);

// sig = HMAC-SHA256(key=bindToken, msg=id|owner|nonce), hex string.
bool bindHmacHex(const char *bindToken, const char *deviceId, const char *owner, const char *nonce, char *outHex, size_t outLen);

// HKDF-SHA256: PRK=HMAC(salt, ikm), OKM=HMAC(PRK, info||0x01). ikm=bindToken, salt=deviceId,
// info="aurora-pair-ack-v1". Output 32 bytes (AES-256 key).
bool bindDeriveKey(const char *bindToken, const char *deviceId, uint8_t outKey[32]);

// AES-256-GCM decrypt: ct and tag are raw bytes; iv 12 bytes; aad=deviceId.
// Writes plaintext to out and its length to outLen; returns false on auth failure.
bool bindAesGcmDecrypt(const uint8_t key[32], const uint8_t *iv, size_t ivLen,
                       const uint8_t *ct, size_t ctLen, const uint8_t *tag, size_t tagLen,
                       const char *aad, uint8_t *out, size_t outMax, size_t *outLen);
