import { cpSync, copyFileSync } from "node:fs";

cpSync("app/static", "dist/static", {recursive:true});
copyFileSync("app/static/index.html", "dist/index.html");
