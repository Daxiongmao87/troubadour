import { createLibrary, defineComponent } from "@openuidev/lang-core";
import { z } from "zod";

const Text = defineComponent({
  name: "Text", description: "Plain text", props: z.object({ text: z.string() }),
});
const Card = defineComponent({
  name: "Card", description: "Group of text items", props: z.object({ children: z.array(Text.ref) }),
});
export const schema = createLibrary({ root: "Card", components: [Card, Text] }).toJSONSchema();
