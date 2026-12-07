import { createV1Hooks } from "./gravitas-core.mjs";

export { parsePatchTargets, toEnvelope } from "./gravitas-core.mjs";

export const GravitasPlugin = async ({ directory }) => createV1Hooks(directory);
