import { createV1Hooks } from "./gravitas-core.mjs";

// OpenCode V1 invokes exported functions as plugin initializers.
export const GravitasPlugin = async ({ directory }) => createV1Hooks(directory);
