from fastapi import FastAPI, Request, HTTPException, Depends
from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from pathlib import Path
from typing import Any, Iterable

from app.calc import available_names
from app.services.correction_approval_service import (
    CorrectionApprovalService,
    CorrectionConflictError,
    CorrectionServiceUnavailable,
    ProposalNotFoundError,
)
from app.services.receipt_service import ReceiptService
from app.services.receipt_list_service import ReceiptListService
from app.services.template_admin_service import (
    ClinicNotFoundError,
    InvalidBasisError,
    TemplateAdminService,
    TemplateBasisConflictError,
)
from app.services import watch_controller
from app.services.watch_controller import (
    DEFAULT_INPUT_DIR,
    WATCH_EDIT_BUSY_MESSAGE,
    WatchBusyError,
    WatchController,
)

templates = Jinja2Templates(directory=Path(__file__).parent / "templates")


def _parse_names(values: Iterable[Any], known_names: Iterable[str] | None = None) -> list[str]:
    """氏名リストを正規化する。

    互換性のため、古い `?names=山田,鈴木` のような壊れたクエリは複数氏名として
    解釈する。ただし `鈴木, 花子` のように実際の氏名そのものにカンマが含まれる
    値は、既知の氏名一覧と一致する場合は分割しない。
    """
    known = {name.strip() for name in (known_names or []) if name and str(name).strip()}
    names: list[str] = []
    for value in values:
        if value is None:
            continue
        raw = str(value).strip()
        if not raw:
            continue
        split_values = [part.strip() for part in raw.split(",") if part.strip()]
        if len(split_values) > 1 and raw not in known:
            for part in split_values:
                if part and part not in names:
                    names.append(part)
            continue
        if raw not in names:
            names.append(raw)
    return names


def _is_safe_file_stem(file_stem: str) -> bool:
    """file_stem が空でなく、パス区切り・バックスラッシュ・`..` を含まないこと（パストラバーサル防止）。"""
    return bool(file_stem) and "/" not in file_stem and "\\" not in file_stem and ".." not in file_stem


def create_app(
    output_dir: str = "output_json",
    db_path: str | None = None,
    input_dir: str | None = None,
    processed_dir: str = "processed",
    failed_dir: str = "failed",
    controller: WatchController | None = None,
    data_dir: str | None = None,
) -> FastAPI:
    """FastAPI アプリケーションを生成するファクトリ関数。テストで使用可能。"""
    controller = controller or WatchController(
        input_dir=input_dir or DEFAULT_INPUT_DIR,
        output_dir=output_dir,
        processed_dir=processed_dir,
        failed_dir=failed_dir,
        db_path=db_path,
        # DATA_DIR は実行時にモジュール変数から解決する（テストからの差し替えを許可）
        data_dir=data_dir or watch_controller.DATA_DIR,
    )
    app = FastAPI()

    def get_output_dir() -> Path:
        return Path(output_dir)

    def get_db_path() -> Path | None:
        db = controller.db_path
        return Path(db) if db else None

    async def get_receipt_service(
        output_dir: Path = Depends(get_output_dir),
        db_path: Path | None = Depends(get_db_path),
    ) -> ReceiptService:
        return ReceiptService(output_dir, db_path)

    def get_template_admin_service(
        db_path: Path | None = Depends(get_db_path),
    ) -> TemplateAdminService:
        return TemplateAdminService(db_path)

    def get_receipt_list_service(
        output_dir: Path = Depends(get_output_dir),
    ) -> ReceiptListService:
        """一覧ページ用サービス（JSON のみ参照、DB 不要）"""
        return ReceiptListService(output_dir)

    def get_correction_approval_service(
        output_dir: Path = Depends(get_output_dir),
        db_path: Path | None = Depends(get_db_path),
    ) -> CorrectionApprovalService:
        """トップページの表示名一覧の上部の補正案サービス（Issue #79）。計算・反映は共有 #75 に委譲済み。"""
        return CorrectionApprovalService(output_dir, db_path)

    def _correction_context(service: CorrectionApprovalService) -> dict:
        """補正セクション断片の文脈（描画時全保留案・month なし・Q1c=A）。"""
        return {"correction_proposals": service.list_pending_proposals()}

    def _require_safe_file_stem(file_stem: str) -> None:
        """パストラバーサル防止: 区切り / `..` を含む file_stem は 400。"""
        if not _is_safe_file_stem(file_stem):
            raise HTTPException(status_code=400, detail="不正な file_stem です")

    async def _list_context(request: Request, service: ReceiptListService, unprocessed: bool = False) -> dict:
        """クエリ（GET）とフォーム（PUT）の双方から一覧の文脈を構築する。

        htmx は include した値をフォーム形式で送るため、PUT では query_params が空になる。
        """
        normal_rows, date_missing_rows = service.load_rows()
        known_names = set()
        for row in normal_rows + date_missing_rows:
            if row.name:
                known_names.add(row.name)

        if request.method == "GET":
            params = request.query_params
            month = params.get("month", "")
            sort = params.get("sort", "asc")
            names = _parse_names(params.getlist("names"), known_names)
            unprocessed = params.get("unprocessed", "").lower() == "true"
        else:
            form = await request.form()
            month = str(form.get("month", ""))
            sort = str(form.get("sort", "asc"))
            names = _parse_names(form.getlist("names"), known_names)
            unprocessed = False
        ctx = service.get_page_context(month, sort, names)
        ctx["unprocessed"] = unprocessed
        if unprocessed:
            normal_rows, date_missing_rows = service.load_rows()
            ctx["date_missing_count"] = len(date_missing_rows)
            ctx["date_missing_rows"] = date_missing_rows
        else:
            ctx["date_missing_count"] = 0
            ctx["date_missing_rows"] = []
        return ctx

    @app.get("/list", response_class=HTMLResponse)
    async def receipt_list_page(
        request: Request,
        service: ReceiptListService = Depends(get_receipt_list_service),
    ):
        """一覧ページ全文（月ナビ + 表）。"""
        context = await _list_context(request, service)
        return templates.TemplateResponse(request=request, name="list.html", context=context)

    @app.get("/list/table", response_class=HTMLResponse)
    async def receipt_list_table(
        request: Request,
        service: ReceiptListService = Depends(get_receipt_list_service),
    ):
        """一覧断片（htmx swap 対象）。氏名チェック・補填額保存後に再描画される。"""
        context = await _list_context(request, service)
        return templates.TemplateResponse(request=request, name="list_table.html", context=context)

    @app.put("/list/items/{file_stem}/compensation", response_class=HTMLResponse)
    async def receipt_list_update_compensation(
        file_stem: str,
        request: Request,
        service: ReceiptListService = Depends(get_receipt_list_service),
    ):
        """補填額を保存し、その月の一覧断片を返す（htmx）。

        [Issue81] watch（scan/pending）と直列化するため exclusive_section でラップする。
        WatchBusyError → 409（detail = WATCH_EDIT_BUSY_MESSAGE）。
        """
        form = await request.form()
        value = form.get("compensation", "")
        try:
            with controller.exclusive_section():
                service.save_compensation(file_stem, value)
        except WatchBusyError as exc:
            raise HTTPException(status_code=409, detail=WATCH_EDIT_BUSY_MESSAGE) from exc
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="File not found")
        context = await _list_context(request, service)
        return templates.TemplateResponse(request=request, name="list_table.html", context=context)

    @app.get("/corrections", response_class=HTMLResponse)
    async def correction_list_fragment(
        request: Request,
        service: CorrectionApprovalService = Depends(get_correction_approval_service),
    ):
        """補正案断片（GET /corrections）。fetch 再取得・テスト用。"""
        return templates.TemplateResponse(
            request=request, name="corrections.html", context=_correction_context(service)
        )

    @app.post("/corrections/{file_stem}/approve", response_class=HTMLResponse)
    async def approve_correction(
        file_stem: str,
        request: Request,
        service: CorrectionApprovalService = Depends(get_correction_approval_service),
    ):
        """明示承認: POST のときのみ共有サービス（#75）の承認・反映を実行する（fetch）。

        表示・選択だけでは承認にならない（受け入れ条件）。proposal 本体は
        サーバー側で再構築する（クライアントから approved_coords 等を受け取らない = 改ざん防止）。

        [PR80-P2-3] busy 事前チェックは廃止。busy 確認から反映完了まで
        controller.exclusive_section()（_scan_lock）でスキャンと直列化する。
        WatchBusyError → 409。断片返却はロック外（既存位置のまま）。
        """
        _require_safe_file_stem(file_stem)
        try:
            with controller.exclusive_section():
                service.approve(file_stem)
        except WatchBusyError as e:
            raise HTTPException(status_code=409, detail=str(e))
        except CorrectionServiceUnavailable as e:
            raise HTTPException(status_code=503, detail=str(e))
        except ProposalNotFoundError as e:
            raise HTTPException(status_code=404, detail=str(e))
        except CorrectionConflictError as e:
            # CorrectionPartialApplyError（部分反映）はサブクラスでここに来る（→ 409）。
            raise HTTPException(status_code=409, detail=str(e))
        return templates.TemplateResponse(
            request=request, name="corrections.html", context=_correction_context(service)
        )

    @app.post("/corrections/{file_stem}/reject", response_class=HTMLResponse)
    async def reject_correction(
        file_stem: str,
        request: Request,
        service: CorrectionApprovalService = Depends(get_correction_approval_service),
    ):
        """明示拒否: 共有 approve を呼ばない（templates / structured data 不変）。

        [PR80-P2-3] 状態変更のみでも承認と同じ exclusive_section 境界でラップする
        （busy 確認から拒否記録まで _scan_lock で直列化）。WatchBusyError → 409。
        """
        _require_safe_file_stem(file_stem)
        try:
            with controller.exclusive_section():
                service.reject(file_stem)
        except WatchBusyError as e:
            raise HTTPException(status_code=409, detail=str(e))
        return templates.TemplateResponse(
            request=request, name="corrections.html", context=_correction_context(service)
        )

    @app.get("/admin/templates", response_class=HTMLResponse)
    async def admin_template_list(
        request: Request,
        service: TemplateAdminService = Depends(get_template_admin_service),
    ):
        """管理画面: clinic と最新 template の一覧（coord_basis / date box 学習有無）"""
        try:
            template_rows = service.list_templates()
        except RuntimeError as e:
            raise HTTPException(status_code=503, detail=str(e))
        return templates.TemplateResponse(
            request=request,
            name="admin_templates.html",
            context={"templates": template_rows},
        )

    @app.post("/admin/templates/{clinic_id}/basis")
    async def admin_toggle_basis(
        clinic_id: str,
        request: Request,
        service: TemplateAdminService = Depends(get_template_admin_service),
    ):
        """coord_basis を date へ手動切替（date box 学習済みのみ許可・冪等）"""
        is_json_request = "application/json" in request.headers.get("content-type", "")
        basis = None
        if is_json_request:
            try:
                basis = (await request.json()).get("basis")
            except Exception:
                basis = None
        else:
            basis = (await request.form()).get("basis")
        try:
            result = service.toggle_basis(clinic_id, str(basis) if basis is not None else "")
        except ClinicNotFoundError:
            raise HTTPException(status_code=404, detail="clinic not found")
        except TemplateBasisConflictError as e:
            raise HTTPException(status_code=409, detail=str(e))
        except InvalidBasisError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except RuntimeError as e:
            raise HTTPException(status_code=503, detail=str(e))
        if is_json_request:
            return result
        return RedirectResponse(url="/admin/templates", status_code=303)

    @app.get("/", response_class=HTMLResponse)
    async def read_root(
        request: Request,
        service: ReceiptService = Depends(get_receipt_service),
        correction_service: CorrectionApprovalService = Depends(get_correction_approval_service),
    ):
        """一覧ページ（操作パネル + 状態バー + 補正案 + 表示名一覧）を表示"""
        items = service.get_all_receipts()
        return templates.TemplateResponse(
            request=request,
            name="index.html",
            context={
                "items": items,
                "ctl": controller.get_status(),
                "correction_proposals": correction_service.list_pending_proposals(),
            },
        )

    @app.get("/{file_stem}", response_class=HTMLResponse)
    async def read_item(
        request: Request,
        file_stem: str,
        service: ReceiptService = Depends(get_receipt_service),
    ):
        """詳細ページを表示"""
        try:
            detail = service.get_receipt_detail(file_stem)
            return templates.TemplateResponse(
                request=request, name="detail.html", context={"file_stem": file_stem, "fields": detail["fields"]}
            )
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="File not found")

    @app.put("/{file_stem}")
    async def update_item(
        file_stem: str,
        request: Request,
        service: ReceiptService = Depends(get_receipt_service),
    ):
        """修正処理"""
        # リクエストボディから修正値を取得（JSONとFormデータの両方に対応）
        content_type = request.headers.get("content-type", "")
        updates = {}
        if "application/json" in content_type:
            try:
                json_data = await request.json()
                for key, value in json_data.items():
                    if key in ["name", "clinic", "amount", "date"]:
                        updates[key] = value
            except Exception:
                pass
        else:
            form_data = await request.form()
            for key, value in form_data.items():
                if key in ["name", "clinic", "amount", "date"]:
                    updates[key] = value

        try:
            with controller.exclusive_section():
                result = service.update_receipt(file_stem, updates)
        except WatchBusyError as exc:
            raise HTTPException(status_code=409, detail=WATCH_EDIT_BUSY_MESSAGE) from exc
        except FileNotFoundError:
            raise HTTPException(status_code=404, detail="File not found")

        # 座標未検出フィールドがある場合、エラー情報をレスポンスに含める
        coord_errors = result.get("coord_errors", [])

        # 更新後の値を含むHTML断片またはエラー情報を返却
        if coord_errors:
            return templates.TemplateResponse(
                request=request,
                name="coord_error.html",
                context={
                    "file_stem": file_stem,
                    "coord_errors": coord_errors,
                    "updated_data": result["data"],
                },
            )

        return {"status": "updated", "data": result["data"]}

    @app.post("/config")
    async def post_config(request: Request):
        """指定フォルダ / 前処理 / DB ファイル を設定する"""
        form = await request.form()
        input_dir = form.get("input_dir")
        if input_dir:
            try:
                controller.set_input_dir(str(input_dir))
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
            except WatchBusyError as e:
                # [PR59-中3] 設定更新は scan lock 内で原子的（スキャン中は 409）
                raise HTTPException(status_code=409, detail=str(e))
        mode = str(form.get("preprocess_mode") or controller.preprocess_mode)
        try:
            controller.set_preprocess_mode(mode)
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        except WatchBusyError as e:
            raise HTTPException(status_code=409, detail=str(e))
        db_path = form.get("db_path")
        if db_path and str(db_path).strip():
            # [PR59-中3] 処理中＋DB 置換は select_db_path 内で scan lock を使って一連化
            try:
                controller.select_db_path(str(db_path).strip())
            except WatchBusyError as e:
                raise HTTPException(status_code=409, detail=str(e))
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
        db_create_path = form.get("db_create_path")
        if db_create_path and str(db_create_path).strip():
            # 初回起動（既存 DB なし）用: 空 DB を新規作成して参照対象にする
            try:
                controller.create_db_path(str(db_create_path).strip())
            except WatchBusyError as e:
                raise HTTPException(status_code=409, detail=str(e))
            except ValueError as e:
                raise HTTPException(status_code=400, detail=str(e))
        return RedirectResponse(url="/", status_code=303)

    @app.post("/watch/start")
    async def watch_start():
        """フォルダ監視を開始する（DB 未選択は 400）"""
        try:
            controller.start_watch()
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        return RedirectResponse(url="/", status_code=303)

    @app.post("/watch/stop")
    async def watch_stop():
        """フォルダ監視を停止する"""
        controller.stop_watch()
        return RedirectResponse(url="/", status_code=303)

    @app.post("/images")
    async def upload_image(request: Request):
        """画像を指定フォルダへコピーする（案C: コピーのみ。処理は watch のポーリングが行う）"""
        if not controller.has_db:
            raise HTTPException(status_code=400, detail="データベースを選択してください")
        form = await request.form()
        image = form.get("image")
        if image is None or not getattr(image, "filename", ""):
            raise HTTPException(status_code=400, detail="画像ファイルを選択してください")
        content = await image.read()
        # [PR59-中3] 処理中/処理待ちの確認とコピーは copy_image 内で scan lock を使って一連化
        try:
            controller.copy_image(image.filename, content)
        except FileExistsError as e:
            # [中-5] 同名の既存画像は上書きせず 409
            raise HTTPException(status_code=409, detail=str(e))
        except WatchBusyError as e:
            # [中-3] 処理中または処理待ち（コピー後〜 structured 生成完了）は 409
            raise HTTPException(status_code=409, detail=str(e))
        except ValueError as e:
            raise HTTPException(status_code=400, detail=str(e))
        # 案C（コピーのみ・即時処理しない）を維持しつつ、ポーリング監視を即始動させることで
        # 「読み込む＝処理開始」という期待に応える（未 ON 時のみ・DB 未選択は手前で 400）
        if not controller.watch_on:
            try:
                controller.start_watch()
            except ValueError:
                pass
        return RedirectResponse(url="/", status_code=303)

    @app.get("/api/status")
    async def api_status():
        """JS ポーリング用の状態 JSON"""
        return controller.get_status()

    return app
