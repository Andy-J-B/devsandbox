import { expect, test } from "vitest";

import { Button } from "./Button";

test("renders", () => {
  expect(Button()).toBe("button");
});
