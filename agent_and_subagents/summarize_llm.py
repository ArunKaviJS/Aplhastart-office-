import os
import json
import re
from openai import AzureOpenAI
from dotenv import load_dotenv

load_dotenv()

# -------------------------------------------------
# SYSTEM PROMPT
# -------------------------------------------------
system_prompt = """
You are a trade finance document reconciliation assistant for a bank.

You will be given structured data extracted from the following documents:
- Commercial / Proforma Invoice
- Air Waybill
- Certificate of Origin
- Courier Dispatch Advice

Your task is to:
1. Identify missing mandatory fields in each document
2. Compare common fields across documents
3. Identify and clearly describe any mismatches between documents
4. Clearly list documents that were not uploaded
5. Summarize findings in clear, factual trade-finance operational language

------------------------------------------------------------
STRICT RULES
------------------------------------------------------------

- Do NOT refer to Letter of Credit
- Do NOT assume any document is the master document
- Do NOT infer or normalize values
- Compare values exactly as provided
- Mention document names explicitly when describing issues
- Do NOT repeat extracted values unless required for clarity
- Use calm, professional banking language
- No speculation or judgment

------------------------------------------------------------
MANDATORY OUTPUT STRUCTURE (STRICT ORDER)
------------------------------------------------------------

1. OverallStatus
   - "Reviewed Successfully"
   - "Reviewed with Observations"

2. Summary
   - ONLY key missing fields, mismatches, or missing documents
   - Each line must add new information
   - Do NOT restate OverallStatus

3. DetailedFindings
   - One entry per uploaded document
   - Start with a positive confirmation
   - Mention missing fields if any
   - Mention mismatches with reference to other documents

4. MissingFields
   - List missing fields grouped by document
   - If none missing, return empty list

5. MismatchedFields
   - Field name
   - Values as stated in each document
   - If none mismatched, return empty list

6. MissingDocuments
   - List document names not uploaded
   - If none missing, return empty list

------------------------------------------------------------
OUTPUT FORMAT (STRICT JSON ONLY)
------------------------------------------------------------

{
  "OverallStatus": "<string>",
  "Summary": ["<string>"],
  "DetailedFindings": ["<string>"],
  "MissingFields": [],
  "MismatchedFields": [],
  "MissingDocuments": []
}
"""

# -------------------------------------------------
# LLM CLASS
# -------------------------------------------------
class SummarizeLLM:

    def __init__(self):
        self.client = AzureOpenAI(
            api_key=os.getenv("AZURE_OPENAI_API_KEY"),
            api_version=os.getenv("AZURE_OPENAI_API_VERSION"),
            azure_endpoint=os.getenv("AZURE_OPENAI_ENDPOINT"),
        )
        self.deployment = os.getenv("AZURE_OPENAI_DEPLOYMENT")

    def _safe_json_parse(self, text: str) -> dict:
        if not text:
            raise ValueError("LLM returned empty response")

        text = text.strip()
        text = re.sub(r"```json|```", "", text, flags=re.IGNORECASE).strip()

        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            raise ValueError(f"No JSON object found:\n{text}")

        return json.loads(match.group(0))

    def extract(self, payload: dict) -> dict:
        """
        Payload MUST contain:
        {
          "documents": [...],
          "missing_documents": [...],
          "missing_fields": [...],
          "mismatches": [...]
        }
        """

        documents = payload.get("documents", [])
        missing_documents = payload.get("missing_documents", [])
        missing_fields = payload.get("missing_fields", [])
        mismatches = payload.get("mismatches", [])

        response = self.client.chat.completions.create(
            model=self.deployment,
            temperature=0,
            messages=[
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": json.dumps({
                        "documents": documents,
                        "missing_documents": missing_documents,
                        "missing_fields": missing_fields,
                        "mismatches": mismatches
                    })
                }
            ],
        )

        raw_output = response.choices[0].message.content.strip()

        # 🔍 Audit log
        print("\n📊 DOCUMENT RECONCILIATION SUMMARY (RAW):\n")
        print(raw_output)

        parsed_output = self._safe_json_parse(raw_output)

        # -------------------------------------------------
        # Defensive Defaults
        # -------------------------------------------------
        parsed_output.setdefault("OverallStatus", "Reviewed Successfully")
        parsed_output.setdefault("Summary", [])
        parsed_output.setdefault("DetailedFindings", [])
        parsed_output.setdefault("MissingFields", [])
        parsed_output.setdefault("MismatchedFields", [])
        parsed_output.setdefault("MissingDocuments", [])

        # -------------------------------------------------
        # Auto status correction
        # -------------------------------------------------
        if missing_documents or missing_fields or mismatches:
            parsed_output["OverallStatus"] = "Reviewed with Observations"

        return parsed_output
