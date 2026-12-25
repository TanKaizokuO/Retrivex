"use client";

import { Wand2 } from "lucide-react";
import { useEffect, useRef, useState } from "react";

import {
  ApplyButtons,
  ApplyChoice,
  RecommendationSummary,
  type Applying,
} from "@/components/builder/apply-dialog";
import { useBuilder } from "@/components/builder/context";
import { Refusal } from "@/components/project/refusal";
import { Button } from "@/components/ui/button";
import { Dialog } from "@/components/ui/dialog";
import { api, toApiError } from "@/lib/api/client";
import type { components } from "@/lib/api/schema";
import type { RecommendationAnswer } from "@/lib/api/types";
import {
  recommendationName,
  recommendationToGraph,
} from "@/lib/recommendation-graph";
import { useLatestRequest } from "@/lib/use-latest-request";

type RecommendRequest =
  components["schemas"]["retrivex__schemas__recommend__RecommendRequest"];

interface Answers {
  doc_type?: string;
  corpus_size?: RecommendRequest["corpus_size"];
  query_type?: RecommendRequest["query_type"];
  priority?: RecommendRequest["priority"];
}

/** The four questions, in order, with the server's enum each one picks from. */
const STEPS = [
  {
    key: "doc_type",
    title: "Document type",
    options: "doc_types",
    words: {} as Record<string, string>,
  },
  {
    key: "corpus_size",
    title: "Corpus size",
    options: "corpus_sizes",
    words: {
      small: "Small: under 100 documents",
      medium: "Medium: 100 to 1,000 documents",
      large: "Large: over 1,000 documents",
    },
  },
  {
    key: "query_type",
    title: "Question type",
    options: "query_types",
    words: {
      factoid: "Factoid: look up a fact",
      "multi-hop": "Multi-hop: combine several passages",
      analytical: "Analytical: compare or summarise",
      conversational: "Conversational: follow-up questions",
    },
  },
  {
    key: "priority",
    title: "Priority",
    options: "priorities",
    words: {
      accuracy: "Accuracy",
      speed: "Speed",
      cost: "Cost",
    },
  },
] as const;

const capitalise = (word: string) =>
  word.charAt(0).toUpperCase() + word.slice(1);

/** The request with the server's own defaults for what the wizard does not ask. */
function requestOf(answers: Required<Answers>): RecommendRequest {
  return {
    ...answers,
    budget: "moderate",
    has_gpu: false,
    has_metadata: false,
  };
}

function Questions({ onClose }: { onClose: () => void }) {
  const { vocabulary } = useBuilder();
  const [step, setStep] = useState(0);
  const [answers, setAnswers] = useState<Answers>({});
  const request = useLatestRequest<RecommendationAnswer>();
  const body = useRef<HTMLDivElement>(null);
  const moved = useRef(false);
  const recommendation =
    request.status === "done" ? request.data : null;
  const shown = recommendation ? STEPS.length : step;

  // The pressed button may be gone after a step, so the new step takes the focus.
  useEffect(() => {
    if (!moved.current) return;
    body.current
      ?.querySelector<HTMLElement>("input:checked, input, [data-focus]")
      ?.focus();
  }, [shown]);

  const go = (to: number) => {
    moved.current = true;
    request.reset();
    setStep(to);
  };
  const ask = () => {
    moved.current = true;
    const sent = requestOf(answers as Required<Answers>);
    request.run(JSON.stringify(sent), async (signal) => {
      const { data } = await api.POST("/api/v1/recommend", {
        body: sent,
        signal,
      });
      return data!;
    });
  };

  if (recommendation) {
    const applying: Applying = {
      recommendation,
      ...recommendationToGraph(recommendation, vocabulary, {
        origin: { kind: "wizard" },
      }),
      name: recommendationName(recommendation, "wizard"),
    };
    return (
      <div ref={body} className="flex min-w-0 flex-col gap-3">
        <h3 data-focus tabIndex={-1} className="font-semibold">
          Recommendation
        </h3>
        <RecommendationSummary applying={applying} />
        <ApplyChoice applying={applying} />
        <div className="flex flex-wrap justify-end gap-2">
          <Button className="mr-auto" onClick={() => go(STEPS.length - 1)}>
            Back
          </Button>
          <ApplyButtons
            applying={applying}
            onDone={onClose}
            onCancel={onClose}
          />
        </div>
      </div>
    );
  }

  const current = STEPS[step];
  const chosen = answers[current.key];
  const options = vocabulary.enums?.[current.options] ?? [];
  const last = step === STEPS.length - 1;
  return (
    <form
      className="flex min-w-0 flex-col gap-3"
      onSubmit={(event) => {
        event.preventDefault();
        if (!chosen) return;
        if (last) ask();
        else go(step + 1);
      }}
    >
      <p className="text-xs text-muted" aria-live="polite">
        Question {step + 1} of {STEPS.length}
      </p>
      <div ref={body}>
        <fieldset key={current.key} className="flex min-w-0 flex-col gap-1">
          <legend className="text-13 font-semibold">{current.title}</legend>
          {options.length === 0 && (
            <p className="text-13">The choices are not available.</p>
          )}
          {options.map((value) => (
            <label key={value} className="flex items-center gap-2 text-13">
              <input
                type="radio"
                name={current.key}
                className="size-4 cursor-pointer accent-accent"
                checked={chosen === value}
                onChange={() => {
                  request.reset();
                  setAnswers({ ...answers, [current.key]: value });
                }}
              />
              {(current.words as Record<string, string>)[value] ??
                capitalise(value)}
            </label>
          ))}
        </fieldset>
      </div>
      {request.status === "error" && (
        <Refusal error={toApiError(request.error)} />
      )}
      <div className="flex flex-wrap justify-end gap-2">
        {step > 0 && (
          <Button className="mr-auto" onClick={() => go(step - 1)}>
            Back
          </Button>
        )}
        <Button onClick={onClose}>Cancel</Button>
        <Button
          type="submit"
          variant="primary"
          disabled={!chosen}
          loading={request.status === "pending"}
        >
          {last ? "See recommendation" : "Next"}
        </Button>
      </div>
    </form>
  );
}

/** Four questions, the server's rules' answer to them, and Apply. */
export function Wizard() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button size="sm" onClick={() => setOpen(true)}>
        <Wand2 aria-hidden className="size-4" />
        Wizard
      </Button>
      <Dialog open={open} onOpenChange={setOpen} title="Pipeline wizard">
        {/* Unmounted on close, which also drops a request under way. */}
        <Questions onClose={() => setOpen(false)} />
      </Dialog>
    </>
  );
}
