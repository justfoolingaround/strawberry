import { render } from "preact";
import { App } from "./components/App";
import { applyTheme, theme } from "./store";
import "@fontsource-variable/roboto-flex";
import "./tokens.generated.css";
import "./system.css";
import "./components.css";
import "./layout.css";

applyTheme(theme.value);

render(<App />, document.getElementById("app")!);
