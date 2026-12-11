/* متصفح لا يوفّر Buffer بينما تعتمد عليه حزم TON و STON.fi، فنوفّره قبل تحميلها. */
import { Buffer } from "buffer";

if (!globalThis.Buffer) globalThis.Buffer = Buffer;
