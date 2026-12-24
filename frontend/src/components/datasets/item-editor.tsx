"use client";

import {
  useLayoutEffect,
  useRef,
  useState,
  type FormEvent,
} from "react";

import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog } from "@/components/ui/dialog";
import { Field, Input, Textarea } from "@/components/ui/field";
import { toApiError } from "@/lib/api/client";
import type { GoldenItem } from "@/lib/api/types";

/** The server's shortest evidence quote. */
const MIN_QUOTE = 25;

type Fields = Pick<
  GoldenItem,
  "group" | "question" | "answer" | "doc" | "evidence"
>;

/**
 * The item as saved. Spans belong to the old quotes and document, so they are dropped when
 * either changed; the server finds them again for a project's dataset.
 */
export function editedItem(before: GoldenItem, fields: Fields): GoldenItem {
  const same =
    (before.doc ?? null) === (fields.doc ?? null) &&
    JSON.stringify(before.evidence ?? []) ===
      JSON.stringify(fields.evidence ?? []);
  return { ...before, ...fields, spans: same ? before.spans : [] };
}

/** What a person can see and change of an item. Spans are the server's, found again on a write. */
function content(item: GoldenItem): string {
  return JSON.stringify([
    item.group,
    item.question,
    item.answer ?? "",
    item.doc ?? null,
    item.evidence ?? [],
    item.source ?? "curated",
    item.kind ?? null,
  ]);
}

export function sameContent(a: GoldenItem, b: GoldenItem): boolean {
  return content(a) === content(b);
}

/** Why this page did not send a save. Its message is shown as it is. */
export class SaveRefused extends Error {}

/** The item is no longer the one the editor started from. */
export class ItemChanged extends SaveRefused {
  constructor(readonly current: GoldenItem) {
    super(
      "This item was changed meanwhile, so nothing was saved. Load the current version to go on; it replaces what you typed.",
    );
  }
}

/** Whether closing would lose something, and whether it may happen at all. */
interface FormState {
  dirty: boolean;
  saving: boolean;
}

/** Saves `fields` over the item the editor started from; see `ItemChanged`. */
type Save = (base: GoldenItem, fields: Fields) => Promise<void>;

function EditorForm({
  item,
  onSave,
  onCancel,
  onState,
}: {
  item: GoldenItem;
  /** A rejection is shown in the form. */
  onSave: Save;
  onCancel: () => void;
  onState: (state: FormState) => void;
}) {
  const [base, setBase] = useState(item);
  const [question, setQuestion] = useState(item.question);
  const [answer, setAnswer] = useState(item.answer ?? "");
  const [group, setGroup] = useState(item.group);
  const [doc, setDoc] = useState(item.doc ?? "");
  const [quotes, setQuotes] = useState(item.evidence ?? []);
  const [tried, setTried] = useState(false);
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);
  const [current, setCurrent] = useState<GoldenItem | null>(null);
  // `saving` lags a fast second submit.
  const running = useRef(false);

  const evidence = quotes.filter((quote) => quote.trim() !== "");
  const dirty =
    question !== base.question ||
    answer !== (base.answer ?? "") ||
    group !== base.group ||
    doc !== (base.doc ?? "") ||
    JSON.stringify(evidence) !== JSON.stringify(base.evidence ?? []);
  useLayoutEffect(() => onState({ dirty, saving }));

  const short = (quote: string) =>
    quote.trim() !== "" && quote.trim().length < MIN_QUOTE;
  const errors = {
    question: question.trim() ? null : "Enter a question.",
    group: group.trim() ? null : "Enter a group.",
    doc:
      evidence.length > 0 && !doc.trim()
        ? "Name the document the evidence is from."
        : null,
  };
  const invalid = Object.values(errors).some(Boolean) || quotes.some(short);

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    setTried(true);
    if (invalid || running.current) return;
    running.current = true;
    onState({ dirty, saving: true });
    setSaving(true);
    setFailure(null);
    setCurrent(null);
    try {
      await onSave(base, {
        question: question.trim(),
        answer: answer.trim(),
        group: group.trim(),
        doc: doc.trim() || null,
        evidence,
      });
    } catch (error) {
      if (error instanceof ItemChanged) setCurrent(error.current);
      setFailure(
        error instanceof SaveRefused
          ? error.message
          : toApiError(error).message,
      );
      setSaving(false);
      running.current = false;
    }
  };

  const load = (fresh: GoldenItem) => {
    setBase(fresh);
    setQuestion(fresh.question);
    setAnswer(fresh.answer ?? "");
    setGroup(fresh.group);
    setDoc(fresh.doc ?? "");
    setQuotes(fresh.evidence ?? []);
    setFailure(null);
    setCurrent(null);
  };

  return (
    <form onSubmit={submit} noValidate className="flex flex-col gap-3">
      <Field label="Question" required error={tried && errors.question}>
        <Textarea
          value={question}
          readOnly={saving}
          onChange={(event) => setQuestion(event.target.value)}
        />
      </Field>
      <Field label="Expected answer">
        <Textarea
          value={answer}
          readOnly={saving}
          onChange={(event) => setAnswer(event.target.value)}
        />
      </Field>
      <Field label="Group" required error={tried && errors.group}>
        <Input
          value={group}
          readOnly={saving}
          maxLength={50}
          onChange={(event) => setGroup(event.target.value)}
        />
      </Field>
      <Field label="Document file name" error={tried && errors.doc}>
        <Input
          value={doc}
          readOnly={saving}
          onChange={(event) => setDoc(event.target.value)}
        />
      </Field>
      {quotes.map((quote, index) => (
        <div key={index} className="flex flex-col items-start gap-1">
          <Field
            label={`Evidence quote ${index + 1}`}
            className="self-stretch"
            hint="Copied word for word from the document."
            error={
              short(quote) ? `Use at least ${MIN_QUOTE} characters.` : undefined
            }
          >
            <Textarea
              value={quote}
              readOnly={saving}
              onChange={(event) =>
                setQuotes(
                  quotes.map((q, i) => (i === index ? event.target.value : q)),
                )
              }
            />
          </Field>
          <Button
            size="sm"
            variant="ghost"
            disabled={saving}
            onClick={() => setQuotes(quotes.filter((_, i) => i !== index))}
          >
            Remove quote {index + 1}
          </Button>
        </div>
      ))}
      <div>
        <Button
          size="sm"
          disabled={saving}
          onClick={() => setQuotes([...quotes, ""])}
        >
          Add evidence quote
        </Button>
      </div>
      {failure && (
        <div
          role="alert"
          className="flex flex-col items-start gap-2 rounded-sm bg-danger-soft p-2 break-words text-danger"
        >
          <p>{failure}</p>
          {current && (
            <Button size="sm" onClick={() => load(current)}>
              Load the current version
            </Button>
          )}
        </div>
      )}
      <div className="flex flex-wrap justify-end gap-2">
        <Button aria-disabled={saving || undefined} onClick={onCancel}>
          Cancel
        </Button>
        <Button type="submit" variant="primary" loading={saving}>
          Save item
        </Button>
      </div>
    </form>
  );
}

export function ItemEditor({
  item,
  onSave,
  onClose,
}: {
  /** The item being edited; null when the editor is closed. */
  item: GoldenItem | null;
  onSave: Save;
  onClose: () => void;
}) {
  const form = useRef<FormState>({ dirty: false, saving: false });
  const [asking, setAsking] = useState(false);
  const discard = useRef(false);

  // Escape, a click outside and both close buttons all come here.
  const close = () => {
    if (form.current.saving) return;
    if (form.current.dirty) setAsking(true);
    else onClose();
  };

  return (
    <>
      <Dialog
        open={item !== null}
        onOpenChange={(open) => !open && close()}
        title="Edit item"
        description={item ? `Item ${item.id}` : undefined}
        size="lg"
      >
        {item && (
          <EditorForm
            key={item.id}
            item={item}
            onSave={onSave}
            onCancel={close}
            onState={(state) => {
              form.current = state;
            }}
          />
        )}
      </Dialog>
      <ConfirmDialog
        open={asking}
        // Both dialogs close in one render. Closing the editor first would leave the focus
        // nowhere: the question still holds it then.
        onOpenChange={(open) => {
          setAsking(open);
          if (!open && discard.current) {
            discard.current = false;
            onClose();
          }
        }}
        title="Discard your changes?"
        body="What you changed in this item has not been saved. Cancel goes back to editing."
        confirmLabel="Discard changes"
        onConfirm={async () => {
          discard.current = true;
        }}
      />
    </>
  );
}
