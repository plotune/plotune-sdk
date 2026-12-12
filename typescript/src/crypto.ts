/** Tokens, nonces and the two handshake proofs of contract version 2. */

import { createHmac, randomBytes, timingSafeEqual } from "node:crypto";

const BASE64URL = /^[A-Za-z0-9_-]+$/;

export function b64url(data: Uint8Array): string {
  return Buffer.from(data).toString("base64url");
}

/** Decode base64url without padding; throw on bad input. */
export function b64urlDecode(text: unknown): Buffer {
  if (typeof text !== "string" || !text || !BASE64URL.test(text) || text.length % 4 === 1) {
    throw new Error("not base64url");
  }
  return Buffer.from(text, "base64url");
}

/** A token: 32 random bytes as base64url without padding. */
export function newToken(): string {
  return b64url(randomBytes(32));
}

/** A nonce: 16 random bytes as base64url without padding. */
export function newNonce(): string {
  return b64url(randomBytes(16));
}

export function isToken(value: unknown): value is string {
  try {
    return b64urlDecode(value).length >= 32;
  } catch {
    return false;
  }
}

export function isNonce(value: unknown): value is string {
  try {
    return b64urlDecode(value).length === 16;
  } catch {
    return false;
  }
}

/** The proof of one side; role is "app" or "extension". */
export function proof(token: string, role: "app" | "extension", extensionNonce: string, appNonce: string): string {
  const message = `plotune-extension-v2:${role}:${extensionNonce}:${appNonce}`;
  return b64url(createHmac("sha256", Buffer.from(token, "ascii")).update(message, "ascii").digest());
}

/** Constant-time comparison of two base64url proofs. */
export function proofMatches(expected: string, received: unknown): boolean {
  if (typeof received !== "string") return false;
  const left = Buffer.from(expected, "utf8");
  const right = Buffer.from(received, "utf8");
  return left.length === right.length && timingSafeEqual(left, right);
}
