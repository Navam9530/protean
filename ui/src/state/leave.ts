import { useStore } from "./store";

/** Leave the editor, as the back arrow does: the latest edits are sent first, and when that did not
 * work the person is told. */
export async function leaveEditor(): Promise<void> {
  if (!(await useStore.getState().close()) && !confirm("Your latest changes could not be saved. Leave anyway?")) return;
}
