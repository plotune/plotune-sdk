/** Errors that become contract error answers. */

import { FIELD_ERROR_MAX, MESSAGE_MAX } from "./contract.ts";

export function clip(text: string, maximum: number): string {
  return text.length <= maximum ? text : text.slice(0, maximum - 1) + "…";
}

/** An answer of type error with a contract error code. */
export class RequestError extends Error {
  readonly code: string;
  readonly fields?: Record<string, string>;

  constructor(code: string, message: string, fields?: Record<string, string>) {
    super(clip(message, MESSAGE_MAX));
    this.code = code;
    if (fields !== undefined) {
      this.fields = Object.fromEntries(
        Object.entries(fields).map(([key, value]) => [key, clip(String(value), FIELD_ERROR_MAX)]),
      );
    }
  }
}

/** Throw from a settings handler: field errors, nothing is applied. */
export class InvalidSettings extends RequestError {
  constructor(fields: Record<string, string>) {
    super("invalid_settings", "The settings were not applied", fields);
  }
}

/** Throw from a panel or warning handler: understood, and not done now.  The app shows the message. */
export class Refused extends RequestError {
  constructor(message: string) {
    super("refused", message);
  }
}

/** A broken protocol; the session closes with 4400. */
export class ProtocolViolation extends Error {}
