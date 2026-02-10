# main.py
import os
import traceback
from typing import Dict, Any
from trp import Document
import boto3
from dotenv import load_dotenv
import time
from agent_and_subagents.document_type_classifier import DocumentTypeClassifier
from agent_and_subagents.invoice_llm_extractor import InvoiceLLMExtractor
from agent_and_subagents.courier_dispatch_advice import CourierDispatchAdviceLLMExtractor
from agent_and_subagents.airway_bill_llm_extractor import AirWaybillLLMExtractor
from agent_and_subagents.certificate_of_origin_llm_extractor import CertificateOfOriginLLMExtractor
from agent_and_subagents.summarize_llm import SummarizeLLM

from email_and_mongo.email_attachment_fetcher import fetch_unread_mbd_emirates_attachments
from email_and_mongo.mongo_trade_finance_store import store_trade_finance_result
from email_and_mongo.email_pdf_merger_uploader import merge_pdfs_unique_and_upload

load_dotenv()

bucket_name = "yc-retails-invoice"
s3_folder = "uploads_trade_finance/"
local_working_folder = "merged_output/"


# -------------------------------------------------
# FINAL REQUIRED OUTPUT FIELDS
# -------------------------------------------------
FINAL_REQUIRED_FIELDS = [
    "Shipping Company",
    "Consignee Name",
    "Invoice Number",
    "Invoice Date",
    "Bill Of Lading Number",
    "Product Code",
    "Consignment Total",
    "HAWB Number",
    "DeclaredValueforcarriage",
    "Shipment Date",
    "Voyage Number",
    "Destination"
]

EXPECTED_DOCUMENTS = {
    "INVOICE": "Commercial / Proforma Invoice",
    "AIR_WAYBILL": "Air Waybill",
    "CERTIFICATE_OF_ORIGIN": "Certificate of Origin",
    "COURIER_DISPATCH_ADVICE": "Courier Dispatch Advice"
}

def init_combined_output():
    return {field: None for field in FINAL_REQUIRED_FIELDS}

# -------------------------------------------------
# GLOBAL FIELD SEARCH MAP
# -------------------------------------------------
FIELD_SEARCH_MAP = {
    "Shipping Company": ["shipping_company", "vessel", "first_carrier"],
    "Consignee Name": ["consignee_name", "consignee_company_name"],
    "Invoice Number": ["invoice_number", "export_invoice_number"],
    "Invoice Date": ["invoice_date", "export_invoice_date"],
    "Bill Of Lading Number": [
        "bill_of_lading_number",
        "bill_of_lading_or_air_waybill_number",
        "air_waybill_number"
    ],
    "Product Code": ["product_code", "Product Code"],
    "Description of Goods": ["description_of_goods", "Description of Goods", "goods_description"],
    "Unit Quantity": ["unit_quantity", "Unit Quantity"],
    "Consignment Total": ["total_amount", "Consignment Total"],
    "HAWB Number": ["hawb_number"],
    "DeclaredValueforcarriage": ["DeclaredValueforcarriage", "DeclaredValueforcarriage"],
    "Shipment Date": ["shipment_date", "Shipment Date", "date_of_departure", "flight_date"],
    "Voyage Number": ["voyage_number", "voyage"],
    "Destination": ["destination", "final_destination"]
}

# -------------------------------------------------
# AWS TEXTRACT
# -------------------------------------------------
AWS_ACCESS_KEY = os.getenv("AWS_ACCESS_KEY")
AWS_SECRET_KEY = os.getenv("AWS_SECRET_KEY")
REGION = os.getenv("REGION", "ap-south-1")

textract_client = boto3.client(
    "textract",
    aws_access_key_id=AWS_ACCESS_KEY,
    aws_secret_access_key=AWS_SECRET_KEY,
    region_name=REGION
)

def normalize_textract_response(textract_output: Dict[str, Any]) -> Dict[str, Any]:
    doc = Document(textract_output)
    normalized = {"lines": []}

    for page in doc.pages:
        for table in page.tables:
            for row in table.rows:
                row_text = " ".join(cell.text.strip() for cell in row.cells if cell.text)
                if row_text:
                    normalized["lines"].append(row_text)

        for line in page.lines:
            if line.text and line.text.strip():
                normalized["lines"].append(line.text.strip())

    return normalized

def run_textract_local(file_path: str) -> Dict[str, Any]:
    try:
        with open(file_path, "rb") as f:
            file_bytes = f.read()

        response = textract_client.analyze_document(
            Document={"Bytes": file_bytes},
            FeatureTypes=["TABLES"]
        )
        return normalize_textract_response(response)
    except Exception:
        traceback.print_exc()
        return {}

# -------------------------------------------------
# FIELD MERGE LOGIC
# -------------------------------------------------
def merge_all_sources(combined_output: dict, extracted_payloads: list):
    for final_field, aliases in FIELD_SEARCH_MAP.items():

        # 🔒 Skip fields that are no longer part of flat combined output
        if final_field not in combined_output:
            continue

        if combined_output[final_field] is not None:
            continue

        for payload in extracted_payloads:
            for key in aliases:
                value = payload.get(key)
                if value not in [None, "", []]:
                    combined_output[final_field] = value
                    break
            if combined_output[final_field]:
                break



def convert_combined_fields_to_list(combined_fields: dict) -> dict:
    """
    Ensures every combined field value is stored as a list.
    """
    updated = {}
    for key, value in combined_fields.items():
        updated[key] = value if isinstance(value, list) else [value]
    return updated

# -------------------------------------------------
# MAIN PIPELINE
# -------------------------------------------------
def main():
    invoice_table = None

    mail_data = fetch_unread_mbd_emirates_attachments()
    attachment_files = mail_data.get("files", [])
    print('attachments files',attachment_files)

    if not attachment_files:
        print("⚠️ No attachments found")
        return {}

    classifier = DocumentTypeClassifier()
    combined_trade_data = init_combined_output()

    documents = []
    
    
    extracted_payloads = []
    detected_doc_types = set()

    for file_path in attachment_files:
        normalized_doc = run_textract_local(file_path)
        if not normalized_doc:
            continue

        doc_type = classifier.classify(normalized_doc)
        detected_doc_types.add(doc_type)

        if doc_type == "INVOICE":
            data = InvoiceLLMExtractor().extract(normalized_doc)
            print('data',data)
            # Preserve table separately
            invoice_table = data.get("InvoiceProductDetails")
            print('invoice table',invoice_table)

        elif doc_type == "COURIER_DISPATCH_ADVICE":
            data = CourierDispatchAdviceLLMExtractor().extract(normalized_doc)

        elif doc_type == "AIR_WAYBILL":
            data = AirWaybillLLMExtractor().extract(normalized_doc)

        elif doc_type == "CERTIFICATE_OF_ORIGIN":
            data = CertificateOfOriginLLMExtractor().extract(normalized_doc)

        else:
            continue

        extracted_payloads.append(data)
        documents.append({
            "document_type": EXPECTED_DOCUMENTS.get(doc_type, doc_type),
            "fields": data
        })
        
    document_types = [doc["document_type"] for doc in documents]
    
    print('type of documents',document_types)

    
    
    expected_doc_names = set(EXPECTED_DOCUMENTS.values())
    received_doc_names = set(document_types)

    missing_documents = sorted(list(expected_doc_names - received_doc_names))

    print("❗ Missing Documents:", missing_documents)
    
    #DETECT MISSING DOCUMENTS
    merge_all_sources(combined_trade_data, extracted_payloads)
    combined_trade_data = convert_combined_fields_to_list(combined_trade_data)
    print('Combined_trade_data',combined_trade_data)


    # -----------------------------
    # CODE-DRIVEN MISSING FIELDS
    # -----------------------------
    missing_fields = []
    for doc in documents:
        for field, value in doc["fields"].items():
            if value in [None, ""]:
                missing_fields.append({
                    "Document": doc["document_type"],
                    "Field": field
                })

    mismatches = []  # LLM must NOT infer

    # -----------------------------
    # LLM SUMMARY (FINAL OUTPUT)
    # -----------------------------
    if invoice_table:
        combined_trade_data["InvoiceProductDetails"] = invoice_table

    final_output = SummarizeLLM().extract({
        "documents": documents,
        "missing_fields": missing_fields,
        "mismatches": mismatches,
        "combined_fields": combined_trade_data,
        "missing_documents": missing_documents 
    })
    
    
    merge_result = merge_pdfs_unique_and_upload(
        attachments=attachment_files,
        folder_path=local_working_folder,
        bucket_name=bucket_name,
        s3_folder=s3_folder,
        aws_access_key=AWS_ACCESS_KEY,
        aws_secret_key=AWS_SECRET_KEY,
        aws_region=REGION
    )

    print("\n✅ MERGED PDF RESULT")
    print(merge_result)

    # -----------------------------
    # 🔥 STORE IN MONGO
    # -----------------------------
    mongo_id = store_trade_finance_result(
        extracted_results=final_output,
        object_url=merge_result["object_url"],
        filename=merge_result["filename"],
        original_s3_file=merge_result["s3_key"],
        email_text="Email subject: Alpha Star - Docs for Freight Forwarding"
    )

    print(f"✅ Stored in MongoDB with ID: {mongo_id}")

    return final_output

# <<<<<<< HEAD

# # -------------------------------------------------
# # Execute
# # -------------------------------------------------
# =======
# >>>>>>> 49f3a16 (finalised structure , added combined fields and seperate table)
if __name__ == "__main__":
    print("🚀 Starting live email processing service for APLHASTAR...")

    while True:
        try:
            print("\n⏳ Checking for new unread email...")
            final_results = main()

            if final_results:
                print("\n🎯 FINAL PIPELINE OUTPUT")
                print(final_results)

        except Exception as e:
            # IMPORTANT: never let the loop die
            print("⚠️ Error occurred:")
            print(str(e))
            traceback.print_exc()

        # Wait before next poll
        print("🕔 Sleeping for 5 seconds...\n")
        time.sleep(5)