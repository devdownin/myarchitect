import { exec } from "node:child_process";
import child_process from "node:child_process";
import subprocess from "node:child_process";

export function runDynamic(userInput, cmd) {
  child_process.exec(cmd);
  eval(userInput);
}
