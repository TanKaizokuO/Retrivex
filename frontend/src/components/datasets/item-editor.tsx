"use client";

import { useState, type FormEvent } from "react";

import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { Field, Input, Textarea } from "@/components/ui/field";
import { toApiError } from "@/lib/api/client";
import type { GoldenItem } from "@/lib/api/types";

/** The server's shortest evidence quote. */
const MIN_QUOTE = 25;

/**
 * The item as saved. Spans belong to the old quotes and document, so they are dropped when
 * either changed; the server finds them again for a project's dataset.
 */
export function editedItem(
  before: GoldenItem,
  fields: Pick<
    GoldenItem,
    "group" | "question" | "answer" | "doc" | "evidence"
  >,
): GoldenItem {
  const same =
    (before.doc ?? null) === (fields.doc ?? null) &&
    JSON.stringify(before.evidence ?? []) ===
      JSON.stringify(fields.evidence ?? []);
  return { ...before, ...fields, spans: same ? before.spans : [] };
}

function EditorForm({
  item,
  onSave,
  onCancel,
}: {
  item: GoldenItem;
  /** A rejection is shown in the form. */
  onSave: (next: GoldenItem) => Promise<void>;
  onCancel: () => void;
}) {
  const [question, setQuestion] = useState(item.question);
  const [answer, setAnswer] = useState(item.answer ?? "");
  const [group, setGroup] = useState(item.group);
  const [doc, setDoc] = useState(item.doc ?? "");
  const [quotes, setQuotes] = useState(item.evidence ?? []);
  const [tried, setTried] = useState(false);
  const [saving, setSaving] = useState(false);
  const [failure, setFailure] = useState<string | null>(null);

  const evidence = quotes.filter((quote) => quote.trim() !== "");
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
    if (invalid || saving) return;
    setSaving(true);
    setFailure(null);
    try {
      await onSave(
        editedItem(item, {
          question: question.trim(),
          answer: answer.trim(),
          group: group.trim(),
          doc: doc.trim() || null,
          evidence,
        }),
      );
    } catch (error) {
      setFailure(toApiError(error).message);
      setSaving(false);
    }
  };

  return (
    <form onSubmit={submit} noValidate className="flex flex-col gap-3">
      <Field label="Question" required error={tried && errors.question}>
        <Textarea
          value={question}
          onChange={(event) => setQuestion(event.target.value)}
        />
      </Field>
      <Field label="Expected answer">
        <Textarea
          value={answer}
          onChange={(event) => setAnswer(event.target.value)}
        />
      </Field>
      <Field label="Group" required error={tried && errors.group}>
        <Input
          value={group}
          maxLength={50}
          onChange={(event) => setGroup(event.target.value)}
        />
      </Field>
      <Field label="Document file name" error={tried && errors.doc}>
        <Input value={doc} onChange={(event) => setDoc(event.target.value)} />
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
            onClick={() => setQuotes(quotes.filter((_, i) => i !== index))}
          >
            Remove quote {index + 1}
          </Button>
        </div>
      ))}
      <div>
        <Button size="sm" onClick={() => setQuotes([...quotes, ""])}>
          Add evidence quote
        </Button>
      </div>
      {failure && (
        <p
          role="alert"
          className="rounded-sm bg-danger-soft p-2 break-words text-danger"
        >
          {failure}
        </p>
      )}
      <div className="flex flex-wrap justify-end gap-2">
        <Button onClick={onCancel}>Cancel</Button>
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
  onSave: (next: GoldenItem) => Promise<void>;
  onClose: () => void;
}) {
  return (
    <Dialog
      open={item !== null}
      onOpenChange={(open) => !open && onClose()}
      title="Edit item"
      description={item ? `Item ${item.id}` : undefined}
      size="lg"
    >
      {item && <EditorForm item={item} onSave={onSave} onCancel={onClose} />}
    </Dialog>
  );
}
