//! Tokens, nonces and the two handshake proofs of contract version 2.

use base64::engine::general_purpose::URL_SAFE_NO_PAD;
use base64::Engine;
use hmac::{Hmac, Mac};
use rand::RngCore;
use sha2::Sha256;

pub fn b64url(data: &[u8]) -> String {
    URL_SAFE_NO_PAD.encode(data)
}

/// Decode base64url without padding.
pub fn b64url_decode(text: &str) -> Option<Vec<u8>> {
    if text.is_empty() || !text.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-' || b == b'_') {
        return None;
    }
    URL_SAFE_NO_PAD.decode(text).ok()
}

fn random(count: usize) -> String {
    let mut bytes = vec![0u8; count];
    rand::thread_rng().fill_bytes(&mut bytes);
    b64url(&bytes)
}

/// A token: 32 random bytes as base64url without padding.
pub fn new_token() -> String {
    random(32)
}

/// A nonce: 16 random bytes as base64url without padding.
pub fn new_nonce() -> String {
    random(16)
}

pub fn is_token(value: &str) -> bool {
    b64url_decode(value).is_some_and(|bytes| bytes.len() >= 32)
}

pub fn is_nonce(value: &str) -> bool {
    b64url_decode(value).is_some_and(|bytes| bytes.len() == 16)
}

/// The proof of one side; *role* is `app` or `extension`.
pub fn proof(token: &str, role: &str, extension_nonce: &str, app_nonce: &str) -> String {
    let mut mac = Hmac::<Sha256>::new_from_slice(token.as_bytes()).expect("HMAC takes any key");
    mac.update(format!("plotune-extension-v2:{role}:{extension_nonce}:{app_nonce}").as_bytes());
    b64url(&mac.finalize().into_bytes())
}

/// Constant-time comparison of two proofs.
pub fn proof_matches(expected: &str, received: &str) -> bool {
    let (left, right) = (expected.as_bytes(), received.as_bytes());
    left.len() == right.len() && left.iter().zip(right).fold(0u8, |acc, (a, b)| acc | (a ^ b)) == 0
}
