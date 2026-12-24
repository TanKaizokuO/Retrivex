import { Checkbox, Field, Input, Select } from "@/components/ui/field";
import { COMPLEXITY_LABELS, type Filters } from "@/lib/guide";

export function FilterBar({
  filters,
  onChange,
}: {
  filters: Filters;
  onChange: (filters: Filters) => void;
}) {
  const set = (change: Partial<Filters>) =>
    onChange({ ...filters, ...change });
  return (
    <div
      role="group"
      aria-label="Filters"
      className="flex flex-wrap items-end gap-x-4 gap-y-2 pb-4"
    >
      <Field label="Search" className="w-64 max-sm:w-full">
        <Input
          type="search"
          value={filters.text}
          onChange={(event) => set({ text: event.target.value })}
        />
      </Field>
      <Field label="Complexity">
        <Select
          value={filters.complexity}
          onChange={(event) =>
            set({ complexity: event.target.value as Filters["complexity"] })
          }
        >
          <option value="any">Any</option>
          {Object.entries(COMPLEXITY_LABELS).map(([value, label]) => (
            <option key={value} value={value}>
              {label}
            </option>
          ))}
        </Select>
      </Field>
      <Field label="Requires LLM">
        <Select
          value={filters.llm}
          onChange={(event) =>
            set({ llm: event.target.value as Filters["llm"] })
          }
        >
          <option value="any">Any</option>
          <option value="yes">Yes</option>
          <option value="no">No</option>
        </Select>
      </Field>
      <Field label="Free only">
        <Checkbox
          checked={filters.freeOnly}
          onChange={(event) => set({ freeOnly: event.target.checked })}
        />
      </Field>
      <Field label="No GPU">
        <Checkbox
          checked={filters.noGpu}
          onChange={(event) => set({ noGpu: event.target.checked })}
        />
      </Field>
    </div>
  );
}
