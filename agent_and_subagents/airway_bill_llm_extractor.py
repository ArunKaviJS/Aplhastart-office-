import os
import json
import re
from openai import AzureOpenAI


class AirWaybillLLMExtractor:
    """
    Extract mandatory fields from AIR WAYBILL (AWB)
    Used by banks to control cargo release
    """

    def __init__(self):
        self.client = AzureOpenAI(
            api_key=os.getenv("AZURE_OPENAI_API_KEY"),
            api_version=os.getenv("AZURE_OPENAI_API_VERSION"),
            azure_endpoint=os.getenv("AZURE_OPENAI_ENDPOINT"),
        )
        self.deployment = os.getenv("AZURE_OPENAI_DEPLOYMENT")

    def _safe_json_parse(self, text: str) -> dict:
        """
        Safely parse JSON from LLM output
        """
        if not text:
            raise ValueError("Empty LLM response")

        text = text.strip()
        text = re.sub(r"```json|```", "", text, flags=re.IGNORECASE).strip()

        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            raise ValueError(f"No JSON object found:\n{text}")

        return json.loads(match.group(0))

    def extract(self, normalized_doc: dict) -> dict:
        """
        Extract AIR WAYBILL mandatory fields
        """

        system_prompt = """
        You are a Trade Finance Air Waybill (AWB) Extraction Engine.

        Document Type: AIR WAYBILL (AWB)

        Banking Purpose:
        - Cargo control
        - Carrier and agent verification
        - Routing and flight validation

        STRICT EXTRACTION RULES:
        - Extract ONLY fields explicitly stated in the document
        - Do NOT guess, infer, normalize, or auto-correct
        - If a field is not clearly present, return null
        - Do NOT add explanations, notes, or comments
        - Output MUST be a single valid JSON object only

        REQUIRED FIELDS TO EXTRACT (EXACTLY THESE – NO MORE, NO LESS):

        {
        "air_waybill_number": null,
        "shipper_name": null,
        "shipper_address": null,
        "shipper_account_number": null,
        "consignee_name": null,
        "consignee_address": null,
        "consignee_account_number": null,
        "issued_by": null,
        "issuing_carriers_agent_name_and_city": null,
        "agents_iata_code": null,
        "agent_account_number": null,
        "airport_of_departure": null,
        "airport_of_destination": null,
        "requested_routing": null,
        "first_carrier": null,
        "flight_date": null
        }
        
        """


        response = self.client.chat.completions.create(
            model=self.deployment,
            temperature=0,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": json.dumps(normalized_doc)},
            ],
        )

        raw_output = response.choices[0].message.content

        # Debug (disable in production)
        print("\n✈️ RAW AWB LLM OUTPUT:\n", raw_output)

        try:
            return self._safe_json_parse(raw_output)
        except Exception as e:
            print("❌ AWB extraction failed:", str(e))
            return {
                "error": "AWB_EXTRACTION_FAILED",
                "raw_llm_output": raw_output
            }
