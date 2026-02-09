# summarize_llm.py
import os
import json
import re
from openai import AzureOpenAI
from dotenv import load_dotenv

load_dotenv()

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
4. Summarize findings in clear, factual trade-finance operational language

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
2. Summary
3. DetailedFindings
4. MissingFields
5. MismatchedFields

------------------------------------------------------------
OUTPUT FORMAT (STRICT JSON ONLY)
------------------------------------------------------------

{
  "OverallStatus": "<string>",
  "Summary": ["<string>"],
  "DetailedFindings": ["<string>"],
  "MissingFields": [],
  "MismatchedFields": []
}
"""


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
        Payload:
        {
          "documents": [...],
          "missing_fields": [...],
          "mismatches": [...],
          "combined_fields": {...}
        }
        """

        documents = payload.get("documents", [])
        missing_fields = payload.get("missing_fields", [])
        mismatches = payload.get("mismatches", [])
        combined_fields = payload.get("combined_fields", {})
        missing_documents = payload.get("missing_documents", [])


        response = self.client.chat.completions.create(
            model=self.deployment,
            temperature=0,
            messages=[
                {"role": "system", "content": system_prompt},
                {
                    "role": "user",
                    "content": json.dumps({
                        "documents": documents,
                        "missing_fields": missing_fields,
                        "mismatches": mismatches
                    })
                }
            ],
        )

        raw_output = response.choices[0].message.content.strip()

        print("\n📊 DOCUMENT RECONCILIATION SUMMARY (RAW):\n")
        print(raw_output)

        parsed_output = self._safe_json_parse(raw_output)

        # -----------------------------
        # Defensive defaults
        # -----------------------------
        parsed_output.setdefault("OverallStatus", "Reviewed Successfully")
        parsed_output.setdefault("Summary", [])
        parsed_output.setdefault("DetailedFindings", [])
        parsed_output.setdefault("MissingFields", [])
        parsed_output.setdefault("MismatchedFields", [])

        # -----------------------------
        # Auto status correction
        # -----------------------------
        if missing_fields or mismatches:
            parsed_output["OverallStatus"] = "Review Required"

        
        # ---------------------------------------
        # FLATTEN combined_fields TO TOP LEVEL
        # ---------------------------------------
        flattened_fields = {}
        for key, value in combined_fields.items():

            # 🔥 TABLE FIELDS PASS THROUGH
            if isinstance(value, dict) and value.get("fieldType") == "table":
                flattened_fields[key] = value
            else:
                flattened_fields[key] = value if isinstance(value, list) else [value]

        # --------------------------------------------------
        # 🔑 FINAL REQUIRED JOIN (THIS IS THE KEY CHANGE)
        # --------------------------------------------------
        final_output = {
            **flattened_fields,   # 🔥 each field at top-level
            "OverallStatus": parsed_output["OverallStatus"],
            "Summary": parsed_output["Summary"],
            "DetailedFindings": parsed_output["DetailedFindings"],
            "MissingFields": parsed_output["MissingFields"],
            "MismatchedFields": parsed_output["MismatchedFields"],
            "MissingDocuments": missing_documents 
            
        }

        return final_output
