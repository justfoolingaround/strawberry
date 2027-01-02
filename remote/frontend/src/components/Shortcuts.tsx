import { helpOpen } from "../palette";
import { isMac, keysOf, SHORTCUTS } from "../shortcuts";
import { Button, Dialog } from "./ui";

/** Every keyboard shortcut, and how to find the rest. */
export function Shortcuts() {
  const mac = isMac();
  return (
    <Dialog
      open={helpOpen.value}
      onClose={() => {
        helpOpen.value = false;
      }}
      title="Keyboard shortcuts"
      icon="keyboard"
      actions={
        <Button
          onClick={() => {
            helpOpen.value = false;
          }}
        >
          Close
        </Button>
      }
    >
      <table class="shortcut-table">
        <tbody>
          {SHORTCUTS.map((s) => (
            <tr key={s.id}>
              <td>{s.does}</td>
              <td class="keys">
                {keysOf(s.id, mac).map((k) => (
                  <kbd key={k}>{k}</kbd>
                ))}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
      <p class="md-body-small">
        In either palette, <kbd>Tab</kbd> switches between going somewhere and running a command; type{" "}
        <kbd>&gt;</kbd> to run a command from the first. Paste a link into the first to add it. Single keys
        work when you are not typing.
      </p>
    </Dialog>
  );
}
