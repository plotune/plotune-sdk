/**
 * The token of method B, kept in the user's data folder (the same folder as
 * the Python SDK's platformdirs user_data_dir(id, "Plotune")).  The file is
 * readable only by the user (0600, folder 0700).
 */

import { chmodSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import { homedir } from "node:os";
import { join } from "node:path";
import { isToken, newToken } from "./crypto.ts";

export function defaultDataDir(extensionId: string): string {
  if (process.platform === "win32") {
    const base = process.env.LOCALAPPDATA ?? join(homedir(), "AppData", "Local");
    return join(base, "Plotune", extensionId);
  }
  if (process.platform === "darwin") return join(homedir(), "Library", "Application Support", extensionId);
  const base = process.env.XDG_DATA_HOME?.trim() || join(homedir(), ".local", "share");
  return join(base, extensionId);
}

function tryChmod(path: string, mode: number): void {
  try {
    chmodSync(path, mode);
  } catch {
    // Not every file system keeps modes.
  }
}

/** Return the stored token, making one at the first start or when *renew* is set. */
export function loadOrCreateToken(directory: string, renew = false): string {
  const path = join(directory, "token");
  if (!renew) {
    try {
      const existing = readFileSync(path, "ascii").trim();
      if (isToken(existing)) {
        tryChmod(path, 0o600);
        tryChmod(directory, 0o700);
        return existing;
      }
    } catch {
      // No token yet.
    }
  }
  const token = newToken();
  mkdirSync(directory, { recursive: true, mode: 0o700 });
  tryChmod(directory, 0o700);
  const temporary = join(directory, `.token-${process.pid}`);
  writeFileSync(temporary, token + "\n", { encoding: "ascii", mode: 0o600 });
  renameSync(temporary, path);
  tryChmod(path, 0o600);
  return token;
}
