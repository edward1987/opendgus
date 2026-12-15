import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { useStore } from "../store";
import type { Api } from "./api";
import type { Project } from "./types";

vi.mock("./api", () => ({ bridge: {} }));
vi.mock("../i18n", () => ({ default: { t: (key: string) => key } }));

function deferred<T>() {
  let resolve!: (value: T) => void;
  const promise = new Promise<T>((done) => { resolve = done; });
  return { promise, resolve };
}

const project: Project = {
  schema_version: 1, name: "Test", description: "",
  display: { profile: null, width: 480, height: 272, rotation: 0 },
  theme: { name: "default", colors: {}, font: "Inter", radius: 10 },
  variables: [],
  pages: [0, 1].map((id) => ({
    id, name: `Page ${id}`, background: { color: "background", gradient: null, image: null }, elements: [], controls: [],
  })),
};

const store = useStore.getState;
const api = {
  putProject: vi.fn<Api["putProject"]>(),
  preview: vi.fn<Api["preview"]>(),
  tool: vi.fn(),
};

describe("editor persistence", () => {
  beforeEach(() => {
    vi.useFakeTimers();
    vi.resetAllMocks();
    useStore.setState({ api: api as unknown as Api, project, folder: "/project" });
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
    useStore.setState(useStore.getInitialState(), true);
  });

  it("waits for edits made during an in-flight save before letting an action proceed", async () => {
    const first = deferred<Awaited<ReturnType<Api["putProject"]>>>();
    const second = deferred<Awaited<ReturnType<Api["putProject"]>>>();
    api.putProject.mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    const initialEdit = { ...project, name: "First edit" };
    store().commit(initialEdit);
    const saving = store().flushSave();
    await Promise.resolve();
    expect(api.putProject).toHaveBeenNthCalledWith(1, initialEdit, expect.any(AbortSignal));

    const nextEdit = { ...project, name: "Second edit" };
    store().commit(nextEdit);
    const onReady = vi.fn();
    const ready = store().requireSavedProject().then(onReady);
    first.resolve({ ok: true, project: initialEdit });
    await Promise.resolve();
    expect(api.putProject).toHaveBeenNthCalledWith(2, nextEdit, expect.any(AbortSignal));
    expect(onReady).not.toHaveBeenCalled();

    const normalised = { ...nextEdit, name: "Saved edit" };
    second.resolve({ ok: true, project: normalised });
    await ready;
    expect(await saving).toBe(true);
    expect(store()).toMatchObject({ project: normalised, saveState: "saved" });
  });

  it("keeps unsaved edits and skips project operations after a failed save", async () => {
    api.putProject.mockRejectedValue(new Error("disk unavailable"));
    const edited = { ...project, name: "Unsaved edit" };
    store().commit(edited);

    await expect(store().openProject("/other")).rejects.toThrow("common.saveRequired");
    await expect(store().applyTool("set_screensaver")).rejects.toThrow("common.saveRequired");
    await store().closeProject();
    expect(api.tool).not.toHaveBeenCalled();
    expect(store()).toMatchObject({ project: edited, folder: "/project", saveState: "error" });

    api.putProject.mockResolvedValueOnce({ ok: true, project: edited });
    await store().closeProject();
    expect(store()).toMatchObject({ project: null, folder: null, saveState: "saved" });
  });

  it("discards a stale preview while its replacement is still debouncing", async () => {
    const first = deferred<Awaited<ReturnType<Api["preview"]>>>();
    api.preview.mockReturnValueOnce(first.promise).mockResolvedValueOnce({ url: "blob:new", issues: [] });
    const revoke = vi.spyOn(URL, "revokeObjectURL");
    vi.stubGlobal("Image", class {
      onload?: () => void;
      set src(_url: string) { void Promise.resolve().then(() => this.onload?.()); }
    });

    store().setPage(1);
    store().refreshPreview();
    first.resolve({ url: "blob:stale", issues: [] });
    await Promise.resolve();
    expect(store().preview).toBeNull();
    expect(revoke).toHaveBeenCalledWith("blob:stale");

    await vi.advanceTimersByTimeAsync(120);
    expect(store().preview).toMatchObject({ pageId: 1, url: "blob:new" });
    await store().closeProject();
    expect(revoke).toHaveBeenCalledWith("blob:new");
    expect(store()).toMatchObject({ preview: null, previewLoading: false });
  });
});
