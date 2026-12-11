/*
 * مفتاح التنفيذ الحقيقي: يُقرأ من متغير بيئة Vite (VITE_EXECUTION_ENABLED).
 * لا شيء آخر في التطبيق يقرأ هذا المتغير، فلا يمكن أن تختلف نتيجة الحاجز بين
 * الواجهة والمحرّك. القيمة الافتراضية — وأي قيمة غير "true" — تعني ورقي فقط.
 */

const raw = typeof import.meta !== "undefined" && import.meta.env
  ? import.meta.env.VITE_EXECUTION_ENABLED
  : undefined;

export const EXECUTION_ENABLED = String(raw ?? "").trim().toLowerCase() === "true";

export const EXECUTION_DISABLED_REASON = EXECUTION_ENABLED
  ? "الإرسال الحقيقي مسموح بمتغير البيئة، لكنه يبقى معطّلاً في واجهة التداول اليدوي حتى المراجعة النهائية."
  : "إرسال المعاملات معطّل: VITE_EXECUTION_ENABLED ليست true. "
    + "كل الصفقات تُنفّذ ورقيًا داخل المتصفح بلا توقيع أو إرسال.";
