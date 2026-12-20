import { render } from "preact";
import { App } from "./components/App";
import { applyTheme, theme } from "./theme";
import "@fontsource-variable/roboto-flex";
import "./tokens.generated.css";
import "./system.css";
import "./components.css";
import "./layout.css";

applyTheme(theme.value);

const root = document.getElementById("app");
if (!root) throw new Error("index.html has no #app to render into");
render(<App />, root);
