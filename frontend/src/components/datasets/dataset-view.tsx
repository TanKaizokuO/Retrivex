"use client";

import { useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useState } from "react";

import {
  editedItem,
  ItemChanged,
  ItemEditor,
  sameContent,
  SaveRefused,
} from "@/components/datasets/item-editor";
import {
  DatasetSourceBadge,
  ItemSourceBadge,
  unresolvedMessage,
} from "@/components/datasets/source-badge";
import { PageHeader } from "@/components/page-header";
import {
  EmptyState,
  ErrorState,
  LoadingState,
  NotFoundState,
} from "@/components/states";
import { Button, LinkButton } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { toast } from "@/components/ui/toast";
import { $api, toApiError } from "@/lib/api/client";
import type { DatasetDetail, GoldenItem } from "@/lib/api/types";
import { useOwnParam } from "@/lib/use-own-param";

const DETAIL = "/api/v1/datasets/{dataset_id}";
const PER_PAGE = 25;

function Item({
  item,
  busy,
  onEdit,
  onDelete,
}: {
  item: GoldenItem;
  busy: boolean;
  onEdit: () => void;
  onDelete: () => void;
}) {
  return (
    <li className="flex min-w-0 flex-col gap-2 rounded-md border border-border bg-surface p-3">
      <div className="flex flex-wrap items-center gap-2 text-xs text-muted">
        <span className="font-mono break-all">{item.id}</span>
        <span className="break-all">Group: {item.group}</span>
        {item.kind && <span className="break-all">Kind: {item.kind}</span>}
        <ItemSourceBadge source={item.source} />
      </div>
      <p className="font-medium break-words whitespace-pre-wrap">
        {item.question}
      </p>
      {item.answer && (
        <p className="break-words whitespace-pre-wrap">{item.answer}</p>
      )}
      {(item.evidence ?? []).map((quote, index) => (
        <blockquote
          key={index}
          className="border-l-2 border-border-strong pl-2 text-xs break-words whitespace-pre-wrap text-muted"
        >
          {quote}
        </blockquote>
      ))}
      <p className="text-xs break-all text-muted">
        {item.doc
          ? `Document: ${item.doc}`
          : "No document: an unanswerable question"}
      </p>
      <div className="flex gap-2">
        {/* Not `disabled`: that drops the focus, which the editor gives back on closing. */}
        <Button
          size="sm"
          aria-disabled={busy || undefined}
          aria-label={`Edit item ${item.id}`}
          onClick={busy ? undefined : onEdit}
        >
          Edit
        </Button>
        <Button
          size="sm"
          variant="ghost"
          disabled={busy}
          aria-label={`Delete item ${item.id}`}
          onClick={onDelete}
        >
          Delete
        </Button>
      </div>
    </li>
  );
}

export function Dataset({ id }: { id: string }) {
  const client = useQueryClient();
  const router = useRouter();
  const init = { params: { path: { dataset_id: id } } };
  const query = $api.useQuery("get", DETAIL, init);
  const update = $api.useMutation("patch", DETAIL, { meta: { silent: true } });
  const remove = $api.useMutation("delete", DETAIL, { meta: { silent: true } });
  const [editing, setEditing] = useState<GoldenItem | null>(null);
  const [deleting, setDeleting] = useState<GoldenItem | null>(null);
  const [dropping, setDropping] = useState(false);
  const [opening, setOpening] = useState(false);
  const [unresolved, setUnresolved] = useState(0);
  const [page, setPage] = useState(1);

  /** The dataset as the server has it now: a write replaces the whole list. */
  const latest = async (): Promise<DatasetDetail> => {
    const fresh = await query.refetch();
    if (fresh.error || !fresh.data) throw fresh.error;
    return fresh.data;
  };

  const write = async (items: GoldenItem[]) => {
    const saved = await update.mutateAsync({ ...init, body: { items } });
    client.setQueryData(["get", DETAIL, init], saved);
    void client.invalidateQueries({ queryKey: ["get", "/api/v1/datasets"] });
    setUnresolved(saved.unresolved?.length ?? 0);
  };

  const edit = async (item: GoldenItem) => {
    setOpening(true);
    try {
      const found = (await latest()).items.find((i) => i.id === item.id);
      if (found) setEditing(found);
      else toast.error("That item has been deleted.");
    } catch (error) {
      toast.error(toApiError(error).message);
    } finally {
      setOpening(false);
    }
  };

  const save = async (
    base: GoldenItem,
    fields: Parameters<typeof editedItem>[1],
  ) => {
    const { items } = await latest();
    const current = items.find((item) => item.id === base.id);
    if (!current) {
      throw new SaveRefused("That item has been deleted; nothing was saved.");
    }
    if (!sameContent(base, current)) throw new ItemChanged(current);
    const next = editedItem(current, fields);
    await write(items.map((item) => (item.id === next.id ? next : item)));
    setEditing((open) => (open?.id === next.id ? null : open));
  };

  if (!query.data) {
    if (!query.isError) return <LoadingState label="Loading the dataset" />;
    const { status } = toApiError(query.error);
    if (status === 404 || status === 422) {
      return (
        <NotFoundState
          what="Dataset"
          href="/datasets"
          linkLabel="Go to datasets"
        />
      );
    }
    return <ErrorState error={query.error} onRetry={() => query.refetch()} />;
  }

  const dataset = query.data;
  const pages = Math.max(1, Math.ceil(dataset.items.length / PER_PAGE));
  const current = Math.min(page, pages);
  const shown = dataset.items.slice(
    (current - 1) * PER_PAGE,
    current * PER_PAGE,
  );
  return (
    <>
      <PageHeader
        title={dataset.name}
        description={dataset.description ?? undefined}
        actions={
          <>
            <LinkButton href="/datasets">All datasets</LinkButton>
            <LinkButton href="/benchmarks">Benchmarks</LinkButton>
            <Button variant="danger" onClick={() => setDropping(true)}>
              Delete dataset
            </Button>
          </>
        }
      />
      <p className="mb-4 flex flex-wrap items-center gap-2 text-13">
        Dataset source: <DatasetSourceBadge source={dataset.source} />
        <span>
          {dataset.item_count} {dataset.item_count === 1 ? "item" : "items"}
        </span>
      </p>
      {unresolved > 0 && (
        <p role="status" className="mb-4 rounded-md bg-warn-soft p-3 text-warn">
          {unresolvedMessage(unresolved)}
        </p>
      )}
      {dataset.items.length === 0 ? (
        <EmptyState title="This dataset has no items" />
      ) : (
        <ul aria-label="Items" className="flex min-w-0 flex-col gap-3">
          {shown.map((item) => (
            <Item
              key={item.id}
              item={item}
              busy={opening}
              onEdit={() => void edit(item)}
              onDelete={() => setDeleting(item)}
            />
          ))}
        </ul>
      )}
      {pages > 1 && (
        <div className="mt-3 flex items-center gap-2 text-13">
          <Button
            size="sm"
            disabled={current <= 1}
            onClick={() => setPage(current - 1)}
          >
            Previous page
          </Button>
          <span>
            Page {current} of {pages}
          </span>
          <Button
            size="sm"
            disabled={current >= pages}
            onClick={() => setPage(current + 1)}
          >
            Next page
          </Button>
        </div>
      )}
      <ItemEditor
        item={editing}
        onSave={save}
        onClose={() => setEditing(null)}
      />
      <ConfirmDialog
        open={deleting !== null}
        onOpenChange={(open) => !open && setDeleting(null)}
        title="Delete this item?"
        body={deleting?.question}
        confirmLabel="Delete item"
        onConfirm={async () => {
          const { items } = await latest();
          await write(items.filter((item) => item.id !== deleting?.id));
        }}
      />
      <ConfirmDialog
        open={dropping}
        onOpenChange={setDropping}
        title="Delete this dataset?"
        body={`“${dataset.name}” and its ${dataset.item_count} items will be removed.`}
        confirmLabel="Delete dataset"
        onConfirm={async () => {
          await remove.mutateAsync(init);
          void client.invalidateQueries({
            queryKey: ["get", "/api/v1/datasets"],
          });
          router.push("/datasets");
        }}
      />
    </>
  );
}

export function DatasetView() {
  const id = useOwnParam("id");
  return <Dataset key={id} id={id} />;
}
