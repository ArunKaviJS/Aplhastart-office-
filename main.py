import os
import time
import traceback
from typing import Dict, Any
from trp import Document
import boto3
from dotenv import load_dotenv

from agent_and_subagents.document_type_classifier import DocumentTypeClassifier
from agent_and_subagents.invoice_llm_extractor import InvoiceLLMExtractor
from agent_and_subagents.courier_dispatch_advice import CourierDispatchAdviceLLMExtractor
from agent_and_subagents.airway_bill_llm_extractor import AirWaybillLLMExtractor
from agent_and_subagents.certificate_of_origin_llm_extractor import CertificateOfOriginLLMExtractor
from agent_and_subagents.summarize_llm import SummarizeLLM

from email_and_mongo.email_attachment_fetcher import fetch_unread_mbd_emirates_attachments
from email_and_mongo.email_pdf_merger_uploader import merge_pdfs_unique_and_upload
from email_and_mongo.mongo_trade_finance_store import store_trade_finance_result

load_dotenv()

# -------------------------------------------------
# Expected document types (NO LC)
# -------------------------------------------------
EXPECTED_DOCUMENT_TYPES = {
    "AIR_WAYBILL": "Air Waybill",
    "CERTIFICATE_OF_ORIGIN": "Certificate of Origin",
    "COURIER_DISPATCH_ADVICE": "Courier Dispatch Advice",
    "INVOICE": "Commercial Invoice"
}

bucket_name = "yc-retails-invoice"
s3_folder = "uploads_trade_finance/"
local_working_folder = "merged_output/"

AWS_ACCESS_KEY = os.getenv("AWS_ACCESS_KEY")
AWS_SECRET_KEY = os.getenv("AWS_SECRET_KEY")
REGION = os.getenv("REGION", "ap-south-1")

textract_client = boto3.client(
    "textract",
    aws_access_key_id=AWS_ACCESS_KEY,
    aws_secret_access_key=AWS_SECRET_KEY,
    region_name=REGION
)

# -------------------------------------------------
# Normalize Textract Output
# -------------------------------------------------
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


# -------------------------------------------------
# Run Textract
# -------------------------------------------------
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
# Main Pipeline
# -------------------------------------------------
def main():
    # --------------------------------------------
    # Step 1: Fetch unread email attachments
    # --------------------------------------------
    mail_data = fetch_unread_mbd_emirates_attachments()
    attachment_files = mail_data.get("files", [])

    print("📂 attachment_files:", attachment_files)

    if not attachment_files:
        print("⚠️ No attachments found")
        return {}

    # --------------------------------------------
    # Step 2: Initialize
    # --------------------------------------------
    classifier = DocumentTypeClassifier()
    final_llm_results = []
    uploaded_doc_types = set()

    # --------------------------------------------
    # Step 3: Process each attachment
    # --------------------------------------------
    for file_path in attachment_files:
        print(f"\n📄 Processing file: {file_path}")

        normalized_doc = run_textract_local(file_path)
        if not normalized_doc:
            print("⚠️ Empty Textract output, skipping")
            continue

        doc_type = classifier.classify(normalized_doc)
        print("📌 Detected doc_type:", doc_type)

        # ✅ Track uploaded document types
        if doc_type in EXPECTED_DOCUMENT_TYPES:
            uploaded_doc_types.add(doc_type)

        extracted_data = None

        if doc_type == "INVOICE":
            extracted_data = InvoiceLLMExtractor().extract(normalized_doc)

        elif doc_type == "COURIER_DISPATCH_ADVICE":
            extracted_data = CourierDispatchAdviceLLMExtractor().extract(normalized_doc)

        elif doc_type == "AIR_WAYBILL":
            extracted_data = AirWaybillLLMExtractor().extract(normalized_doc)

        elif doc_type == "CERTIFICATE_OF_ORIGIN":
            extracted_data = CertificateOfOriginLLMExtractor().extract(normalized_doc)

        else:
            print("ℹ️ Unsupported document type, included for reference only")

        final_llm_results.append({
            "file_name": os.path.basename(file_path),
            "doc_type": doc_type,
            "extracted_data": extracted_data
        })

    # --------------------------------------------
    # Step 4: Identify Missing Documents (CODE-DRIVEN)
    # --------------------------------------------
    missing_documents = [
        EXPECTED_DOCUMENT_TYPES[key]
        for key in EXPECTED_DOCUMENT_TYPES
        if key not in uploaded_doc_types
    ]

    print("❗ Missing Documents:", missing_documents)

    # --------------------------------------------
    # Step 5: Run Summary LLM (NO LC CHECK)
    # --------------------------------------------
    summarized_data = SummarizeLLM().extract({
        "documents": final_llm_results,
        "missing_documents": missing_documents
    })

    # --------------------------------------------
    # Step 6: Merge PDFs & Upload to S3
    # --------------------------------------------
    merge_result = merge_pdfs_unique_and_upload(
        attachments=attachment_files,
        folder_path=local_working_folder,
        bucket_name=bucket_name,
        s3_folder=s3_folder,
        aws_access_key=AWS_ACCESS_KEY,
        aws_secret_key=AWS_SECRET_KEY,
        aws_region=REGION
    )

    # --------------------------------------------
    # Step 7: Store in MongoDB
    # --------------------------------------------
    mongo_id = store_trade_finance_result(
        extracted_results=summarized_data,
        object_url=merge_result["object_url"],
        filename=merge_result["filename"],
        original_s3_file=merge_result["s3_key"],
        email_text="Email subject: Alpha Star - Docs for Freight Forwarding"
    )

    # --------------------------------------------
    # Step 8: Final Output
    # --------------------------------------------
    return {
        "documents_extracted": final_llm_results,
        "summary": summarized_data,
        "missing_documents": missing_documents,
        "merged_pdf": merge_result,
        "mongo_id": mongo_id
    }



# -------------------------------------------------
# Execute
# -------------------------------------------------
if __name__ == "__main__":
    final_results = main()
    print("\n🎯 FINAL PIPELINE OUTPUT")
    print(final_results)
