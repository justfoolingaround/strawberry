import { useEffect, useId, useState } from "preact/hooks";
import { ApiError, api } from "../api";
import { type Draft, type Field, fieldsOf, patchOf, problemsOf, shownValue } from "../extensionSettings";
import { sentence } from "../format";
import { reportError } from "../session";
import { toast } from "../toasts";
import type { Extension, SettingsForm } from "../types";
import {
  Button,
  Choice,
  Dialog,
  Glyph,
  Group,
  Icon,
  IconButton,
  Loading,
  Setting,
  SwitchRow,
  TextField,
} from "./ui";

/** What an extension's row says under its name. */
function supportingOf(e: Extension): string {
  if (e.state === "failed") return `Not working: ${e.problem ?? "it did not load"}`;
  return e.description || (e.kind === "dependency" ? "Used by other extensions" : "");
}

/** Every extension the server found, with a way into the settings of those that have some. */
export function ExtensionsGroup() {
  const [found, setFound] = useState<Extension[] | null>(null);
  const [open, setOpen] = useState<Extension | null>(null);
  useEffect(() => {
    api.extensions().then(setFound, reportError);
  }, []);
  return (
    <Group title="Extensions">
      {found === null ? (
        <p class="note md-body-medium" role="status">
          <Loading small /> Finding extensions…
        </p>
      ) : (
        found.map((e) => (
          <div class="li" key={e.id}>
            <span class="avatar" aria-hidden="true">
              {e.icon ? <Glyph icon={e.icon} /> : <Icon name="settings" />}
            </span>
            <span class="li-text">
              <span class="md-body-large">{e.name}</span>
              <span class="li-supporting md-body-medium">{supportingOf(e)}</span>
            </span>
            {e.settings && <IconButton icon="tune" label={`${e.name} settings`} onClick={() => setOpen(e)} />}
          </div>
        ))
      )}
      {open && <ExtensionSettings extension={open} onClose={() => setOpen(null)} />}
    </Group>
  );
}

/** One extension's settings: read when opened, edited here, sent only on Save. */
function ExtensionSettings({ extension, onClose }: { extension: Extension; onClose: () => void }) {
  const [form, setForm] = useState<SettingsForm | null>(null);
  const [draft, setDraft] = useState<Draft>({});
  const [problems, setProblems] = useState<Record<string, string>>({});
  const [saving, setSaving] = useState(false);
  useEffect(() => {
    api.extensionSettings(extension.id).then(setForm, (error: unknown) => {
      reportError(error);
      onClose();
    });
  }, [extension.id, onClose]);

  const fields = form ? fieldsOf(form) : [];
  const edit = (name: string, value: string | boolean | null) => {
    setDraft((d) => ({ ...d, [name]: value }));
    setProblems(({ [name]: _, ...rest }) => rest);
  };
  const save = async () => {
    const { patch, problems: wrong } = patchOf(fields, draft);
    setProblems(wrong);
    if (Object.keys(wrong).length > 0) return;
    setSaving(true);
    try {
      setForm(await api.saveExtensionSettings(extension.id, patch));
      setDraft({});
      toast(`${extension.name} settings saved`, "success");
      onClose();
    } catch (error) {
      const refused = error instanceof ApiError ? problemsOf(error.detail) : null;
      if (refused) setProblems(refused);
      else reportError(error);
    } finally {
      setSaving(false);
    }
  };

  const changed = Object.keys(draft).length > 0;
  return (
    <Dialog
      open
      onClose={onClose}
      title={`${extension.name} settings`}
      icon="tune"
      actions={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="filled" disabled={!form || !changed} loading={saving} onClick={() => void save()}>
            Save
          </Button>
        </>
      }
    >
      {form === null ? (
        <p class="note" role="status">
          <Loading small /> Reading the settings…
        </p>
      ) : (
        <div class="ext-form">
          {fields.map((field) => (
            <FieldControl
              key={field.name}
              field={field}
              value={shownValue(field, form, draft)}
              clearing={draft[field.name] === null}
              problem={problems[field.name] ?? null}
              onEdit={(value) => edit(field.name, value)}
            />
          ))}
        </div>
      )}
    </Dialog>
  );
}

/** The control a setting needs, by what kind of value it holds. */
function FieldControl({
  field,
  value,
  clearing,
  problem,
  onEdit,
}: {
  field: Field;
  value: string | boolean;
  clearing: boolean;
  problem: string | null;
  onEdit: (value: string | boolean | null) => void;
}) {
  const id = useId();
  const described = field.description ? { supporting: field.description } : {};
  const wrong = problem ? { error: problem } : {};
  const text = (typed: string | boolean) => onEdit(String(typed));
  switch (field.kind) {
    case "switch":
      return <SwitchRow checked={value === true} onChange={onEdit} label={field.title} {...described} />;
    case "choice":
      return (
        <Setting label={field.title} supporting={field.description}>
          <Choice
            label={field.title}
            value={String(value)}
            options={field.options.map((o) => ({ value: o, label: sentence(o) }))}
            onChange={onEdit}
          />
        </Setting>
      );
    case "number":
      return (
        <TextField
          id={id}
          label={field.title}
          value={String(value)}
          onInput={text}
          inputMode={field.whole ? "numeric" : "decimal"}
          {...(field.unit ? { suffix: field.unit } : {})}
          {...described}
          {...wrong}
        />
      );
    case "text":
      return (
        <TextField
          id={id}
          label={field.title}
          value={String(value)}
          onInput={text}
          {...described}
          {...wrong}
        />
      );
    case "secret":
      return (
        <div class="ext-secret">
          <TextField
            id={id}
            type="password"
            autoComplete="off"
            label={field.title}
            value={String(value)}
            onInput={text}
            {...described}
            {...secretNote(field, clearing)}
            {...wrong}
          />
          {field.set && !clearing && (
            <Button icon="delete" onClick={() => onEdit(null)}>
              Clear
            </Button>
          )}
        </div>
      );
    default:
      return (
        <Setting label={field.title} supporting={field.description || "This setting cannot be changed here."}>
          <span class="md-body-medium li-supporting">Not editable here</span>
        </Setting>
      );
  }
}

/** What a secret field says about the value it never shows, in place of its description. */
function secretNote(field: Extract<Field, { kind: "secret" }>, clearing: boolean): { supporting?: string } {
  if (clearing) return { supporting: "It will be cleared when you save." };
  return field.set ? { supporting: "It is set. Type to replace it, or leave it empty to keep it." } : {};
}
