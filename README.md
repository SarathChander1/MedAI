# MediFlow - Medical AI Pipeline

<div align="center">

![Python](https://img.shields.io/badge/Python-3.10+-blue.svg)
![FastAPI](https://img.shields.io/badge/FastAPI-0.110+-green.svg)
![License](https://img.shields.io/badge/License-MIT-yellow.svg)

**An intelligent medical document ingestion and classification system powered by AI**

[Features](#features) • [Installation](#installation) • [Usage](#usage) • [API Documentation](#api-documentation) • [Architecture](#architecture)

</div>

---

## Overview

MediFlow is a robust backend system designed to automate the ingestion, classification, extraction, and routing of medical reports for healthcare networks. Built with FastAPI and leveraging state-of-the-art NLP models, it provides secure, HIPAA-compliant document processing capabilities.

## Features

- **Multi-Format Ingestion**: Support for PDF, HL7, FHIR, JSON, CSV, DICOM, and image formats
- **AI-Powered Classification**: Automatic report type detection using transformer-based NLP
- **OCR Capabilities**: Extract text from scanned documents and images using Tesseract
- **Critical Case Detection**: Automatically flag urgent medical findings
- **Secure API**: HTTP Basic Authentication with role-based access control
- **Audit Logging**: Comprehensive logging for compliance and traceability
- **Modern Web UI**: Responsive dashboard for document upload and management

## Installation

### Prerequisites

- Python 3.10+
- [Tesseract OCR](https://github.com/tesseract-ocr/tesseract) (for image processing)

### Setup

1. **Clone the repository**

   ```bash
   git clone https://github.com/SarathChander1/MedAI.git
   cd MedAI
   ```

2. **Create virtual environment**

   ```bash
   python -m venv .venv

   # Windows
   .venv\Scripts\activate

   # Linux/macOS
   source .venv/bin/activate
   ```

3. **Install dependencies**

   ```bash
   pip install -r requirements.txt
   ```

4. **Configure environment**

   ```bash
   # Create .env file
   cp .env.example .env

   # Edit with your credentials
   APP_USERNAME=admin
   APP_PASSWORD=your_secure_password
   ```

5. **Configure Tesseract OCR path** (Windows)

   Update the Tesseract path in `ingestion_api.py` if installed in a different location.

## Usage

### Start the Server

```bash
uvicorn ingestion_api:app --reload --host 0.0.0.0 --port 8000
```

### Access the Application

- **Web Dashboard**: http://localhost:8000
- **API Documentation**: http://localhost:8000/docs
- **ReDoc**: http://localhost:8000/redoc

### Default Credentials

```
Username: admin
Password: mediflow123
```

> **Note**: Change default credentials in production!

## API Documentation

### Endpoints

| Method   | Endpoint        | Description                         |
| -------- | --------------- | ----------------------------------- |
| `POST`   | `/ingest`       | Upload and process medical document |
| `GET`    | `/records`      | List all processed records          |
| `GET`    | `/records/{id}` | Get specific record details         |
| `DELETE` | `/records/{id}` | Delete a record                     |

### Supported File Formats

| Category   | Formats                  |
| ---------- | ------------------------ |
| Documents  | PDF, TXT, DOC, DOCX      |
| Images     | JPG, PNG, DICOM          |
| Structured | HL7, FHIR JSON, XML, CSV |

### Example Request

```bash
curl -X POST "http://localhost:8000/ingest" \
  -u admin:mediflow123 \
  -F "file=@medical_report.pdf"
```

## Architecture

```
┌─────────────────────────────────────────────────────────────┐
│                     MediFlow Pipeline                        │
├─────────────────────────────────────────────────────────────┤
│                                                              │
│  ┌──────────┐   ┌──────────┐   ┌──────────┐   ┌──────────┐  │
│  │ Ingestion│ → │Validation│ → │  NLP/ML  │ → │ Routing  │  │
│  │   API    │   │& Parsing │   │Classifier│   │  Engine  │  │
│  └──────────┘   └──────────┘   └──────────┘   └──────────┘  │
│        │              │              │              │        │
│        ▼              ▼              ▼              ▼        │
│  ┌─────────────────────────────────────────────────────────┐ │
│  │              Audit Logging & Compliance                  │ │
│  └─────────────────────────────────────────────────────────┘ │
│                                                              │
└─────────────────────────────────────────────────────────────┘
```

## Security & Compliance

- **Encryption**: All data encrypted at rest and in transit (TLS/SSL)
- **Authentication**: HTTP Basic Auth with secure credential storage
- **Audit Trail**: Complete logging of all access and modifications
- **HIPAA Ready**: Designed with healthcare compliance in mind

## Project Structure

```
MedAI/
├── ingestion_api.py      # Main FastAPI application
├── requirements.txt      # Python dependencies
├── static/
│   └── index.html        # Web dashboard
├── uploads/              # Processed document storage
└── README.md
```

## Roadmap

- [ ] Multi-agent routing system
- [ ] PostgreSQL integration
- [ ] Redis caching layer
- [ ] Advanced NLP entity extraction
- [ ] Real-time dashboard updates
- [ ] Docker containerization

## Contributing

Contributions are welcome! Please feel free to submit a Pull Request.

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.

## Author

**Sarath Chander**

---

<div align="center">
Made with ❤️ for Healthcare
</div>
