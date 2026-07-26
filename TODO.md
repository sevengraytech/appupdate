# KYC Image Display in Admin Panel - Implementation Plan

## Backend Changes (`backend/routers/admin.py`)
- [x] Add `front_image_url` and `selfie_url` to the KYC list endpoint response
- [x] Create new `GET /admin/kyc/{submission_id}` endpoint for single KYC detail

## Frontend Changes (`frontend/admin.html`)
- [x] Update `openKYCModal()` to use new dedicated endpoint
- [x] Update modal to display actual images (front + selfie) with zoom
- [x] Add CSS for image display (thumbnails, lightbox, etc.)

