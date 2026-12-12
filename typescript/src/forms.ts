/**
 * Settings forms: a fluent builder with the field set of contract version 2.
 *
 * The app draws the form in the extension's source configuration window.
 * Defaults are kept for the initial values; they are not part of the schema.
 */

import { LABEL_MAX } from "./contract.ts";

export type FieldDefinition = Record<string, any> & { type: string; label: string };
export interface SettingsSchema {
  layout: { type: "tab" | "group"; label: string; fields: string[] }[];
  fields: Record<string, FieldDefinition>;
}

export type OptionValue = string | number;
/** A choice option: [value, label], {value, label} or a plain value (its own label). */
export type OptionInput = [OptionValue, string] | { value: OptionValue; label: string } | OptionValue;
export interface ChoiceOption {
  value: OptionValue;
  label: string;
}

const FIELD_TYPES = ["text", "password", "number", "combobox", "checkbox", "file", "button", "switch", "choice", "slider"];
/** Sent only to an app that announced panels; others get the type on the right. */
const PANEL_FIELD_TYPES: Record<string, string> = { switch: "checkbox", slider: "number", choice: "combobox" };
const BUTTON = Symbol("button");

export function checkLabel(label: unknown, maximum = LABEL_MAX): string {
  if (typeof label !== "string" || !label) throw new Error("a label is a non-empty string");
  if (label.length > maximum) throw new Error(`a label is at most ${maximum} characters: ${label}`);
  return label;
}

function asNumber(value: unknown, what: string): number {
  if (typeof value !== "number" || !Number.isFinite(value)) throw new Error(`${what} is a finite number`);
  return value;
}

/** Choice options as [{value, label}]: 1 to 64, values and labels unique. */
export function normalizeOptions(options: Iterable<OptionInput>): ChoiceOption[] {
  const result: ChoiceOption[] = [];
  for (const option of options) {
    let value: unknown;
    let label: unknown;
    if (Array.isArray(option)) [value, label] = option;
    else if (typeof option === "object" && option !== null) ({ value, label } = option);
    else [value, label] = [option, String(option)];
    if (typeof value !== "string" && typeof value !== "number") {
      throw new Error(`an option value is a string or a number: ${String(value)}`);
    }
    result.push({ value, label: checkLabel(label) });
  }
  if (!result.length || result.length > 64) throw new Error("a choice has 1 to 64 options");
  if (new Set(result.map((o) => o.value)).size !== result.length) throw new Error("choice option values are unique");
  if (new Set(result.map((o) => o.label)).size !== result.length) throw new Error("choice option labels are unique");
  return result;
}

interface NumberOptions {
  default?: number;
  min?: number;
  max?: number;
  step?: number;
  unit?: string;
  required?: boolean;
}

function numberDefinition(type: string, key: string, label: string, options: NumberOptions): FieldDefinition {
  const definition: FieldDefinition = { type, label: checkLabel(label) };
  if (options.min !== undefined) definition.min = asNumber(options.min, "min");
  if (options.max !== undefined) definition.max = asNumber(options.max, "max");
  if (definition.min !== undefined && definition.max !== undefined && definition.min > definition.max) {
    throw new Error(`field ${key}: min is larger than max`);
  }
  if (options.step !== undefined) {
    if (asNumber(options.step, "step") <= 0) throw new Error(`field ${key}: step is above 0`);
    definition.step = options.step;
  }
  if (options.unit !== undefined) {
    if (typeof options.unit !== "string" || options.unit.length > 32) throw new Error("a unit is at most 32 characters");
    definition.unit = options.unit;
  }
  definition.required = Boolean(options.required);
  return definition;
}

/** One tab or group of a form.  Every add* returns this section. */
export class SectionBuilder {
  private readonly section: { fields: string[] };
  private readonly form: FormLayout;

  constructor(section: { fields: string[] }, form: FormLayout) {
    this.section = section;
    this.form = form;
  }

  private add(key: string, definition: FieldDefinition, initial: unknown): this {
    if (typeof key !== "string" || !key) throw new Error("a field key is a non-empty string");
    if (key in this.form.fields) throw new Error(`field ${key} is already defined`);
    if (["id", "type", "re"].includes(key)) throw new Error(`field key ${key} is reserved`);
    this.form.fields[key] = definition;
    this.form.defaults.set(key, initial);
    this.section.fields.push(key);
    return this;
  }

  addText(key: string, label: string, options: { default?: string; required?: boolean } = {}): this {
    return this.add(key, { type: "text", label: checkLabel(label), required: Boolean(options.required) }, options.default ?? "");
  }

  /** A password; the extension never sends its value back. */
  addPassword(key: string, label: string, options: { required?: boolean } = {}): this {
    return this.add(key, { type: "password", label: checkLabel(label), required: Boolean(options.required) }, false);
  }

  addNumber(key: string, label: string, options: NumberOptions = {}): this {
    return this.add(key, numberDefinition("number", key, label, options), asNumber(options.default ?? 0, "a default"));
  }

  /** A slider.  Apps without panels draw it as a number field. */
  addSlider(key: string, label: string, options: NumberOptions = {}): this {
    const definition = numberDefinition("slider", key, label, { min: 0, max: 100, ...options });
    return this.add(key, definition, asNumber(options.default ?? definition.min, "a default"));
  }

  addCombobox(key: string, label: string, options: string[], settings: { default?: string; required?: boolean } = {}): this {
    const choices = options.map(String);
    if (!choices.length) throw new Error(`field ${key}: a combobox needs options`);
    const initial = settings.default && choices.includes(settings.default) ? settings.default : choices[0];
    return this.add(
      key,
      { type: "combobox", label: checkLabel(label), options: choices, required: Boolean(settings.required) },
      initial,
    );
  }

  addCheckbox(key: string, label: string, options: { default?: boolean } = {}): this {
    return this.add(key, { type: "checkbox", label: checkLabel(label) }, Boolean(options.default));
  }

  /** An on/off switch.  Apps without panels draw it as a checkbox. */
  addSwitch(key: string, label: string, options: { default?: boolean } = {}): this {
    return this.add(key, { type: "switch", label: checkLabel(label) }, Boolean(options.default));
  }

  /** One of *options*.  Apps without panels draw it as a combobox of the labels. */
  addChoice(key: string, label: string, options: Iterable<OptionInput>, settings: { default?: OptionValue; required?: boolean } = {}): this {
    const choices = normalizeOptions(options);
    const values = choices.map((option) => option.value);
    const initial = settings.default !== undefined && values.includes(settings.default) ? settings.default : values[0];
    return this.add(
      key,
      { type: "choice", label: checkLabel(label), options: choices, required: Boolean(settings.required) },
      initial,
    );
  }

  /** A file the user picks; the handler reads it through the app. */
  addFile(key: string, label: string, options: { required?: boolean; accept?: string[] } = {}): this {
    const definition: FieldDefinition = { type: "file", label: checkLabel(label), required: Boolean(options.required) };
    if (options.accept !== undefined) {
      definition.accept = options.accept.map((item) => {
        const text = String(item).replace(/^\.+/, "").toLowerCase();
        if (!text || text.includes(".")) throw new Error(`field ${key}: a file format has no dot`);
        return text;
      });
    }
    return this.add(key, definition, null);
  }

  /** A button; the app sends settings.action with its key. */
  addButton(key: string, label: string): this {
    return this.add(key, { type: "button", label: checkLabel(label) }, BUTTON);
  }
}

/** A settings form: tabs and groups of fields, plus their defaults. */
export class FormLayout {
  readonly sections: { type: "tab" | "group"; label: string; fields: string[] }[] = [];
  readonly fields: Record<string, FieldDefinition> = {};
  /** @internal */
  readonly defaults = new Map<string, unknown>();

  addTab(label: string): SectionBuilder {
    return this.section("tab", label);
  }

  addGroup(label: string): SectionBuilder {
    return this.section("group", label);
  }

  private section(type: "tab" | "group", label: string): SectionBuilder {
    const section = { type, label: checkLabel(label), fields: [] as string[] };
    this.sections.push(section);
    return new SectionBuilder(section, this);
  }

  toSchema(): SettingsSchema {
    const schema: SettingsSchema = {
      layout: this.sections.map((section) => ({ ...section, fields: [...section.fields] })),
      fields: Object.fromEntries(Object.entries(this.fields).map(([key, value]) => [key, { ...value }])),
    };
    validateSchema(schema);
    return schema;
  }

  initialValues(): Record<string, unknown> {
    const values: Record<string, unknown> = {};
    for (const [key, value] of this.defaults) if (value !== BUTTON) values[key] = value;
    return values;
  }

  buttonKeys(): string[] {
    return [...this.defaults].filter(([, value]) => value === BUTTON).map(([key]) => key);
  }
}

/** The schema for an app without panels: switch, slider and choice become checkbox, number and combobox. */
export function downgradeSchema(schema: SettingsSchema): SettingsSchema {
  const fields: Record<string, FieldDefinition> = {};
  for (const [key, definition] of Object.entries(schema.fields)) {
    const replacement = PANEL_FIELD_TYPES[definition.type];
    if (replacement === undefined) {
      fields[key] = definition;
      continue;
    }
    fields[key] = { ...definition, type: replacement };
    if (definition.type === "choice") fields[key].options = definition.options.map((option: ChoiceOption) => option.label);
  }
  return { layout: schema.layout, fields };
}

/** Throw when *schema* is not a settings schema of version 2. */
export function validateSchema(schema: any): asserts schema is SettingsSchema {
  if (typeof schema !== "object" || schema === null) throw new Error("a settings schema is an object");
  const { layout, fields } = schema;
  if (!Array.isArray(layout) || typeof fields !== "object" || fields === null) {
    throw new Error("a settings schema has layout and fields");
  }
  const seen = new Map<string, number>();
  for (const section of layout) {
    if (section?.type !== "tab" && section?.type !== "group") throw new Error("a layout section is a tab or a group");
    checkLabel(section.label);
    if (!Array.isArray(section.fields)) throw new Error("a layout section has a fields list");
    for (const name of section.fields) seen.set(name, (seen.get(name) ?? 0) + 1);
  }
  for (const [name, count] of seen) {
    if (!(name in fields)) throw new Error(`layout names unknown field ${name}`);
    if (count !== 1) throw new Error(`field ${name} is in more than one section`);
  }
  for (const [name, definition] of Object.entries<any>(fields)) {
    if (!seen.has(name)) throw new Error(`field ${name} is not in a section`);
    if (!FIELD_TYPES.includes(definition?.type)) throw new Error(`field ${name} has an unknown type`);
    checkLabel(definition.label);
    if (["checkbox", "switch", "button"].includes(definition.type)) {
      if ("required" in definition) throw new Error(`field ${name}: required is not allowed here`);
    } else if (typeof (definition.required ?? false) !== "boolean") {
      throw new Error(`field ${name}: required is a boolean`);
    }
    if (definition.type === "combobox") {
      const options = definition.options;
      if (!Array.isArray(options) || !options.length || !options.every((o: unknown) => typeof o === "string")) {
        throw new Error(`field ${name}: options is a non-empty list of strings`);
      }
    }
    if (definition.type === "choice") normalizeOptions(definition.options ?? []);
  }
}
