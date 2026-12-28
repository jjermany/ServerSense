import "@testing-library/jest-dom/vitest";
import { configure } from "@testing-library/react";

// The default one-second wait is too short for a full Settings page on a slow machine.
configure({ asyncUtilTimeout: 5000 });
