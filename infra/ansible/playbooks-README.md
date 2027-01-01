See docs/runbooks/aws-lab.md for the full procedure. Quick reference:

    python -m venv .venv && . .venv/bin/activate && pip install -r requirements-controller.txt
    ansible-galaxy collection install -r requirements.yml -p ./collections
    export QF_SSM_STAGING_BUCKET=... QF_ARTIFACTS_BUCKET=... QF_ECR_REGISTRY=... \
           QF_PYTHON_IMAGE_DIGEST=sha256:... QF_WEB_IMAGE_DIGEST=sha256:...
    ansible-playbook site.yml            # first run
    ansible-playbook site.yml            # second run: expect changed=0
