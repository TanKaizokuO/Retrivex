import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Activity, StrictMode, useState } from "react";
import { describe, expect, it, vi } from "vitest";

import { ProviderBadge } from "@/components/provider-badge";
import { ScoreBar } from "@/components/score-bar";
import { EmptyState, ErrorState, NotFoundState } from "@/components/states";
import { StatusBadge } from "@/components/status-badge";
import { Button } from "@/components/ui/button";
import { ConfirmDialog } from "@/components/ui/confirm-dialog";
import { Dialog } from "@/components/ui/dialog";
import { Field, Input, Switch } from "@/components/ui/field";
import { Menu } from "@/components/ui/menu";
import { Table, Td, Th } from "@/components/ui/table";
import { ApiError } from "@/lib/api/errors";

function Editor({ onOpenChange }: { onOpenChange?: (open: boolean) => void }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button onClick={() => setOpen(true)}>Rename project</Button>
      <Dialog
        open={open}
        onOpenChange={(next) => {
          setOpen(next);
          onOpenChange?.(next);
        }}
        title="Rename project"
      >
        <Field label="Name">
          <Input />
        </Field>
      </Dialog>
    </>
  );
}

describe("Dialog", () => {
  it("focuses the first field, closes on Escape and gives the focus back", async () => {
    const actor = userEvent.setup();
    render(<Editor />);
    const trigger = screen.getByRole("button", { name: "Rename project" });
    await actor.click(trigger);
    expect(screen.getByRole("dialog")).toHaveAccessibleName("Rename project");
    expect(screen.getByLabelText("Name")).toHaveFocus();
    await actor.keyboard("{Escape}");
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
    await waitFor(() => expect(trigger).toHaveFocus());
  });

  it("stays open in strict mode and closes when its page is hidden", async () => {
    const actor = userEvent.setup();
    const changed = vi.fn();
    const page = (mode: "visible" | "hidden") => (
      <StrictMode>
        <Activity mode={mode}>
          <Editor onOpenChange={changed} />
        </Activity>
      </StrictMode>
    );
    const view = render(page("visible"));
    await actor.click(screen.getByRole("button", { name: "Rename project" }));
    expect(screen.getByRole("dialog")).toBeInTheDocument();
    expect(changed).not.toHaveBeenCalled();
    await act(async () => view.rerender(page("hidden")));
    await act(async () => view.rerender(page("visible")));
    expect(changed).toHaveBeenCalledWith(false);
    expect(screen.queryByRole("dialog")).not.toBeInTheDocument();
  });
});

function Delete({ onConfirm }: { onConfirm: () => Promise<void> }) {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Menu
        trigger={<Button>Actions</Button>}
        items={[
          { label: "Delete", danger: true, onSelect: () => setOpen(true) },
        ]}
      />
      <ConfirmDialog
        open={open}
        onOpenChange={setOpen}
        title="Delete project?"
        body="This cannot be undone."
        confirmLabel="Delete project"
        onConfirm={onConfirm}
      />
    </>
  );
}

describe("ConfirmDialog", () => {
  const open = async () => {
    const actor = userEvent.setup();
    screen.getByRole("button", { name: "Actions" }).focus();
    await actor.keyboard("{Enter}");
    await actor.keyboard("{Enter}");
    await screen.findByRole("alertdialog");
    return actor;
  };

  it("opens from a menu with Cancel focused and confirms nothing on its own", async () => {
    const onConfirm = vi.fn(async () => {});
    render(<Delete onConfirm={onConfirm} />);
    const actor = await open();
    expect(screen.getByRole("button", { name: "Cancel" })).toHaveFocus();
    await actor.keyboard("{Enter}");
    await waitFor(() =>
      expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument(),
    );
    expect(onConfirm).not.toHaveBeenCalled();
    await waitFor(() =>
      expect(screen.getByRole("button", { name: "Actions" })).toHaveFocus(),
    );
  });

  it("runs once on confirm and closes", async () => {
    let finish = () => {};
    const onConfirm = vi.fn(
      () => new Promise<void>((resolve) => (finish = resolve)),
    );
    render(<Delete onConfirm={onConfirm} />);
    const actor = await open();
    const confirm = screen.getByRole("button", { name: "Delete project" });
    await actor.click(confirm);
    await actor.click(confirm);
    await actor.keyboard("{Escape}");
    expect(screen.getByRole("alertdialog")).toBeInTheDocument();
    expect(confirm).toHaveAttribute("aria-busy", "true");
    expect(onConfirm).toHaveBeenCalledTimes(1);
    await act(async () => finish());
    expect(screen.queryByRole("alertdialog")).not.toBeInTheDocument();
  });

  it("stays open with the error when it fails", async () => {
    const onConfirm = vi.fn(async () => {
      throw new ApiError({
        status: 409,
        code: "BAD_REQUEST",
        message: "The project is in use.",
        requestId: "req-9",
      });
    });
    render(<Delete onConfirm={onConfirm} />);
    const actor = await open();
    await actor.click(screen.getByRole("button", { name: "Delete project" }));
    const dialog = screen.getByRole("alertdialog");
    expect(await within(dialog).findByRole("alert")).toHaveTextContent(
      "The project is in use.Request ID: req-9",
    );
  });
});

describe("controls", () => {
  it("wires a field's label, hint and error to its control", () => {
    render(
      <Field label="Chunk size" hint="In characters." error="Too large.">
        <Input />
      </Field>,
    );
    const input = screen.getByRole("textbox", { name: "Chunk size" });
    expect(input).toBeInvalid();
    expect(input).toHaveAccessibleDescription("In characters. Too large.");
  });

  it("labels a switch", async () => {
    render(
      <Field label="Rerank">
        <Switch />
      </Field>,
    );
    const toggle = screen.getByRole("switch", { name: "Rerank" });
    await userEvent.setup().click(toggle);
    expect(toggle).toBeChecked();
  });

  it("keeps a loading button focusable and inert", async () => {
    const onClick = vi.fn();
    const onSubmit = vi.fn((event) => event.preventDefault());
    render(
      <form onSubmit={onSubmit}>
        <input aria-label="Name" />
        <Button type="submit" loading onClick={onClick}>
          Save
        </Button>
      </form>,
    );
    const actor = userEvent.setup();
    await actor.click(screen.getByRole("button", { name: "Save" }));
    await actor.type(screen.getByLabelText("Name"), "x{Enter}");
    expect(onClick).not.toHaveBeenCalled();
    expect(onSubmit).not.toHaveBeenCalled();
    expect(screen.getByRole("button", { name: "Save" })).toBeEnabled();
  });

  it("sorts from a button in the column head", async () => {
    const onSort = vi.fn();
    render(
      <Table aria-label="Files">
        <thead>
          <tr>
            <Th sort="ascending" onSort={onSort}>
              Name
            </Th>
            <Th numeric>Size</Th>
          </tr>
        </thead>
        <tbody>
          <tr>
            <Td>a.txt</Td>
            <Td numeric>12 KB</Td>
          </tr>
        </tbody>
      </Table>,
    );
    const [name, size] = screen.getAllByRole("columnheader");
    expect(name).toHaveAttribute("aria-sort", "ascending");
    expect(size).not.toHaveAttribute("aria-sort");
    // A head stands above its cells; by default browsers centre it.
    expect(name).toHaveClass("text-left");
    expect(size).toHaveClass("text-right");
    await userEvent
      .setup()
      .click(within(name).getByRole("button", { name: "Name" }));
    expect(onSort).toHaveBeenCalledOnce();
  });
});

describe("states and badges", () => {
  it("tells empty, error and not found apart", async () => {
    const onRetry = vi.fn();
    render(
      <>
        <EmptyState title="No documents" />
        <ErrorState
          error={
            new ApiError({ status: 503, code: "DATABASE_ERROR", message: "Down" })
          }
          onRetry={onRetry}
        />
        <NotFoundState what="Project" href="/projects" linkLabel="All projects" />
      </>,
    );
    expect(screen.getByRole("heading", { name: "No documents", level: 2 }));
    expect(screen.getByRole("alert")).toHaveTextContent("Down");
    expect(
      screen.getByRole("heading", { name: "Project not found", level: 1 }),
    ).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole("button", { name: "Retry" }));
    expect(onRetry).toHaveBeenCalledOnce();
  });

  it("writes every status and score as words", () => {
    render(
      <>
        <StatusBadge status="failed" />
        <ProviderBadge provider="fake" />
        <ProviderBadge provider="retrivex" />
        <ScoreBar value={0.8} />
        <ScoreBar value={0.6} />
        <ScoreBar value={0.59} />
        <ScoreBar value={null} />
      </>,
    );
    for (const text of [
      "Failed",
      "Stub LLM",
      "Offline hash embedder",
      "High",
      "Medium",
      "Low",
      "Not available",
    ]) {
      expect(screen.getByText(text)).toBeInTheDocument();
    }
  });
});
