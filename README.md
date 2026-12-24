# Smart Restaurant

Smart Restaurant là đồ án xây dựng hệ thống quản lý nhà hàng trên nền web. Đề tài xuất phát từ nhu cầu liên kết đặt bàn, gọi món, chế biến, tồn kho và thanh toán trong một quy trình thống nhất. Các chức năng dự báo, gợi ý món và tối ưu phân ca hỗ trợ người quản lý chuẩn bị hàng hóa và nhân sự từ dữ liệu đã ghi nhận.

## Thông tin thực hiện

| Nội dung | Thông tin |
| --- | --- |
| Trường | Đại học Tài nguyên và Môi trường TP.HCM |
| Sinh viên | Nguyễn Đức Mạnh |
| Mã sinh viên | 1150080147 |
| Lớp | K11-THMT |
| Giảng viên hướng dẫn | ThS. Nguyễn Duy Tuấn |

## Mục đích và người sử dụng

Hệ thống phục vụ ba nhóm người dùng chính. Quản lý được cấp các nghiệp vụ quản trị theo quyền của tài khoản, đồng thời có khu vực công việc cá nhân.

| Nhóm | Các chức năng chính |
| --- | --- |
| Quản trị viên và quản lý | Quản lý thực đơn, đặt bàn, nhóm bàn, sơ đồ phục vụ, đơn hàng, hóa đơn, thanh toán, kho, nhà cung cấp, mua hàng, công thức món, thành viên, báo cáo và các màn hình AI. Quản lý nhân sự, lịch làm, chấm công, bảng lương theo quyền được cấp. |
| Nhân viên | Xem công việc cá nhân, đăng ký ca theo tuần, lịch chính thức, chấm công khuôn mặt, lương và hồ sơ cá nhân. Sử dụng POS, xem đơn, nhận khách và phục vụ trong phạm vi được phân công. |
| Khách hàng | Xem thực đơn, nhận gợi ý món, trò chuyện với trợ lý nhà hàng, đặt một hoặc nhiều bàn, chọn món trước, thanh toán cọc, gọi thêm qua QR, theo dõi đơn, hóa đơn, lịch sử mua hàng và hạng thành viên. |

Quyền thao tác được kiểm tra tại máy chủ. Hiện thao tác xác nhận đã làm món và đã phục vụ thuộc Admin. Bếp hiển thị ba nhóm Chờ chế biến, Chờ phục vụ và Đã phục vụ.

## Các nghiệp vụ liên thông

- Một lượt đặt nhiều bàn có một mã chung, một khoản cọc và một đơn phục vụ chung. Món gọi qua QR có thông tin bàn để giao đúng vị trí.
- Mức cọc lấy từ cấu hình. Với chính sách cố định theo bàn, số tiền yêu cầu được tính cho nhóm khi tạo lượt đặt. Webhook hoặc đối soát Stripe hợp lệ xác nhận thanh toán.
- Khi lập hóa đơn, tiền giảm giá được tính trước khi áp dụng cọc. Liên kết cọc với hóa đơn bảo đảm việc khấu trừ được ghi nhận một lần.
- Khả năng bán món dựa trên công thức và tồn khả dụng sau lượng nguyên liệu đã cam kết. Hệ thống kiểm tra lại tại máy chủ khi xác nhận đơn và ghi xuất kho khi hoàn thành chế biến.
- Các nghiệp vụ đặt bàn và kho sử dụng giao dịch PostgreSQL, khóa bản ghi và mã yêu cầu chống gửi trùng.
- Lịch sử hóa đơn đủ điều kiện được dùng chung cho báo cáo, dự báo và gợi ý. Thông tin nguồn gốc giao dịch vẫn phục vụ đối soát thực thu.
- Session và cookie riêng cho ba khu vực giúp sử dụng đồng thời trên cùng một trình duyệt.

## Công nghệ sử dụng

| Thành phần | Công nghệ và vai trò |
| --- | --- |
| Máy chủ ứng dụng | Python, Django và Django ORM xử lý biểu mẫu, phân quyền, nghiệp vụ và truy vấn dữ liệu. |
| Cơ sở dữ liệu | PostgreSQL `smart_restaurant` lưu dữ liệu nghiệp vụ và phiên đăng nhập. Psycopg là trình điều khiển kết nối. |
| Giao diện | Django Template, HTML, CSS và JavaScript hiển thị dữ liệu, xử lý tương tác và bố cục responsive. |
| Cập nhật trực tiếp | Django Channels, Daphne và WebSocket gửi thông báo thay đổi đơn, bếp, thanh toán và bàn. |
| Dữ liệu và dự báo | NumPy, pandas, scikit-learn và XGBoost phục vụ xử lý chuỗi thời gian, huấn luyện và đánh giá mô hình. |
| Truy hồi kiến thức | Sentence Transformers, FAISS và rank-bm25 phục vụ chatbot tìm nội dung liên quan. |
| Nhận diện khuôn mặt | MediaPipe hỗ trợ phát hiện mốc khuôn mặt và kiểm tra mẫu. FaceNet tạo vector đặc trưng, ONNX Runtime thực thi mô hình, OpenCV xử lý ảnh. |
| Thanh toán | Stripe SDK tạo Checkout và xác minh sự kiện thanh toán cọc trong Test Mode. |
| QR và tài nguyên | qrcode tạo mã QR, Pillow xử lý ảnh, WhiteNoise phục vụ static khi chạy cấu hình tương ứng. |
| Email | Django email backend kết nối Mailtrap khi có cấu hình, phục vụ luồng quên mật khẩu. |
| Kết nối điện thoại | Cloudflare Quick Tunnel chuyển truy cập HTTPS công khai đến QR Gateway LOCAL. |

Lớp Channels mặc định dùng bộ nhớ của tiến trình. Có thể cấu hình Redis qua `CHANNEL_REDIS_URL` khi triển khai nhiều tiến trình và cần truyền sự kiện giữa chúng.

## Mô hình và thuật toán

### Dự báo kinh doanh

Seasonal Naive là phương pháp thống kê lấy mức của chu kỳ trước làm tham chiếu cho chu kỳ tương ứng. Với dữ liệu theo ngày, mã hiện tại sử dụng chu kỳ tuần. Phương pháp này không có bước học trọng số như Random Forest.

Smart Forecasting V2 còn đánh giá trung bình theo thứ, Linear Regression, Ridge Regression, Random Forest và XGBoost. Mô hình được chọn riêng theo chỉ số bằng kiểm định theo thời gian, sau đó mới đánh giá tập kiểm thử. Các đặc trưng gồm thứ trong tuần, cuối tuần, giá trị trễ và thống kê cửa sổ lịch sử.

Artifact V2 hiện lưu phương pháp cho doanh thu là Seasonal Naive, số đơn là trung bình theo thứ và số phần món là Random Forest. Phương pháp thực sự được phục vụ còn phụ thuộc tính phù hợp của artifact với dữ liệu hiện tại. Khi thiếu artifact hợp lệ, hệ thống có phương pháp dự phòng và hiển thị thông tin phương pháp. Trang dự báo đọc kết quả đã lưu, không huấn luyện lại mỗi lần mở.

### Dự báo nguyên liệu

Nhu cầu nguyên liệu được tổng hợp từ số phần dự kiến của từng món nhân với định lượng trong công thức. Kế hoạch kết hợp tồn hiện tại, lượng đã cam kết, tồn tối thiểu, tồn an toàn và thời gian nhập hàng.

Khi đủ lịch sử, hệ thống có thể dùng mức tiêu thụ bình quân. Nếu thiếu công thức hoặc lịch sử phù hợp thì hiển thị nguyên nhân thiếu dữ liệu. Cảnh báo dự báo hỗ trợ nhập hàng, còn khả năng nhận đơn được quyết định bằng tồn kho khả dụng thực tế.

### Gợi ý món theo lịch sử

Content-Based Filtering sử dụng thuộc tính món như danh mục, khoảng giá và nguyên liệu. Collaborative Filtering khai thác mức tương đồng từ lịch sử tương tác và mua hàng. Điểm kết hợp được xếp hạng lại để tăng đa dạng danh mục, đồng thời lọc món ngừng phục vụ hoặc thiếu nguyên liệu.

Khách chưa có lịch sử được xử lý theo dữ liệu phổ biến và ngữ cảnh sẵn có. Danh sách gợi ý là kết quả hỗ trợ lựa chọn, không bảo đảm phản ánh đầy đủ khẩu vị.

### Chatbot và truy hồi kiến thức

Sentence Transformer là mô hình đã được huấn luyện trước, dùng để chuyển câu hỏi và tài liệu thành vector ngữ nghĩa. Dự án dùng mô hình đa ngôn ngữ trong manifest pretrained.

FAISS lưu và tìm các vector gần với câu hỏi. Vector được chuẩn hóa nên tích vô hướng tương ứng độ tương đồng cosine. BM25 bổ sung tín hiệu khớp từ khóa. Hybrid Reranking trong mã hiện tại kết hợp điểm ngữ nghĩa, BM25 chuẩn hóa và độ phủ từ khóa theo trọng số 0,65 / 0,25 / 0,10.

Chatbot còn gọi các nghiệp vụ lấy thực đơn, giá, tồn kho và gợi ý theo tài khoản. Việc tạo chỉ mục kiến thức là tác vụ riêng, không chạy lại mỗi lần gửi tin nhắn.

### Chấm công khuôn mặt

MediaPipe và FaceNet là các mô hình pretrained. FaceNet tạo embedding cho mẫu khuôn mặt để so sánh cosine với hồ sơ đã đăng ký. Đây là bước trích đặc trưng và đối chiếu, khác với huấn luyện lại FaceNet cho từng nhân viên.

Chấm công kiểm tra đúng tài khoản, hồ sơ, ca đã duyệt, thời gian hợp lệ và điều kiện bảo mật hiện hành. Thao tác kiểm tra nhận diện riêng không tự ghi giờ công.

### Tối ưu phân ca

Genetic Algorithm là thuật toán tìm kiếm tối ưu bằng quần thể phương án, chọn lọc, lai ghép và đột biến. Dữ liệu đầu vào gồm nhu cầu nhân sự, chức vụ và đăng ký đã được duyệt. Các ràng buộc gồm trùng giờ, nghỉ tối thiểu 11 giờ và giới hạn nhân sự.

Lịch tối ưu là đề xuất để người có quyền xem xét và công bố. Thuật toán này không phải mô hình pretrained.

## Cấu trúc thư mục

| Đường dẫn | Nhiệm vụ |
| --- | --- |
| `manage.py` | Điểm chạy các lệnh quản trị Django. |
| `restaurant_system/` | Settings, URL gốc, ASGI và giới hạn truy cập qua tunnel. |
| `customers/` | Model, view, service, phân quyền và các nghiệp vụ của hệ thống. |
| `customers/ai/` | Dự báo, gợi ý, chatbot, nhận diện và các thuật toán liên quan. |
| `customers/migrations/` | Lịch sử thay đổi cấu trúc cơ sở dữ liệu, hiện có migration 0040 cho nhóm bàn. |
| `customers/management/commands/` | Lệnh kiểm tra, chuẩn bị mô hình, tạo chỉ mục và huấn luyện offline. |
| `templates/` | Template khách hàng, nhân viên, quản trị và thành phần dùng chung. |
| `static/` | CSS, JavaScript, ảnh món, font và thư viện giao diện. |
| `staticfiles/` | Kết quả gom static phục vụ cấu hình chạy tương ứng. |
| `ai_models/` | Artifact dự báo, gợi ý, chỉ mục chatbot và manifest mô hình pretrained. |
| `scripts/` | Script khởi động, chuẩn bị tài nguyên và các công cụ kiểm tra. |
| `artifacts/` | Kết quả nghiệm thu cần giữ, gói QR và bản sao lưu LOCAL. |
| `docs/`, `evidence/`, `ai_verification/` | Tài liệu và minh chứng từ các đợt thực hiện. |
| `.venv/` | Môi trường Python đang sử dụng trên máy LOCAL. |
| `START_SMART_RESTAURANT.bat` | Điểm khởi động chính thức trên Windows. |

## Chuẩn bị môi trường

Máy LOCAL hiện dùng Windows, Python trong `.venv` và PostgreSQL. Để chạy lại trên máy này, ưu tiên giữ môi trường đã cài, các artifact và cấu hình đang hoạt động.

Ở bản thư mục LOCAL được kiểm tra khi viết README, các file `requirements.txt`, `requirements-production.txt` và `requirements-dev.txt` chưa có tại thư mục gốc. Khi cài trên máy mới cần bổ sung bộ phụ thuộc tương thích từ bản phát hành tương ứng. Các nhóm thư viện trực tiếp trong mã có thể cài bằng các lệnh sau trong PowerShell.

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install Django channels daphne psycopg[binary] dj-database-url whitenoise
.\.venv\Scripts\python.exe -m pip install numpy pandas scikit-learn xgboost sentence-transformers faiss-cpu rank-bm25
.\.venv\Scripts\python.exe -m pip install mediapipe onnxruntime opencv-python Pillow qrcode stripe requests
```

Đây là danh sách nhóm phụ thuộc chính, chưa phải bộ khóa phiên bản thay thế môi trường đã nghiệm thu. Các thư viện native, đặc biệt MediaPipe, FAISS và ONNX Runtime, cần phiên bản có wheel tương thích Python và Windows.

### PostgreSQL và cấu hình

Hệ thống vận hành trên database `smart_restaurant`. Khi dùng máy LOCAL hiện tại, giữ nguyên database cùng các bảng đã có. Máy mới cần một database PostgreSQL đã được chuẩn bị hoặc phục hồi từ bản sao lưu được phép sử dụng.

Nếu chưa có `.env`, sao chép mẫu rồi tự điền các giá trị trong môi trường riêng.

```powershell
Copy-Item .env.example .env
```

Các biến cần kiểm tra gồm `DJANGO_SECRET_KEY`, `DB_NAME`, `DB_USER`, `DB_PASSWORD`, `DB_HOST`, `DB_PORT`. Có thể dùng `DATABASE_URL` nếu môi trường triển khai cấu hình theo URL. Hãy kiểm tra đúng database trước khi áp dụng migration.

```powershell
.\.venv\Scripts\python.exe manage.py check
.\.venv\Scripts\python.exe manage.py showmigrations customers
.\.venv\Scripts\python.exe manage.py migrate --plan
```

Chỉ chạy `manage.py migrate` sau khi sao lưu và xem kế hoạch thay đổi. Migration đã đánh dấu áp dụng không cần thực hiện lại thủ công.

Thanh toán cọc cần các biến Stripe Test Mode theo settings, gồm `STRIPE_SECRET_KEY` và `STRIPE_WEBHOOK_SECRET`. Cấu hình email dùng các biến `EMAIL_*` trong mẫu. Các giá trị bí mật chỉ lưu trong môi trường riêng.

### Chuẩn bị mô hình

Kiểm tra `ai_models/pretrained/manifest.json` và vị trí cache trước khi chạy FaceID hoặc chatbot. Script sau tải tài nguyên pretrained và cấu hình manifest.

```powershell
.\.venv\Scripts\python.exe scripts/setup_models.py
```

Nếu cache đã có đủ tài nguyên, có thể kiểm tra hash và sử dụng lại bằng `--reuse-existing`. Sau khi có embedding model, chỉ mục chatbot có thể được tạo bằng lệnh sau.

```powershell
.\.venv\Scripts\python.exe manage.py rebuild_chatbot_index
```

Các lệnh trên tạo hoặc cập nhật tài nguyên mô hình, chỉ cần dùng khi chuẩn bị máy hoặc thay đổi nguồn kiến thức. Việc huấn luyện dự báo offline nằm trong lệnh `train_operational_demand`. Xem `--help` trước khi chọn phạm vi dữ liệu và chế độ xuất bản.

## Khởi động LOCAL

Chạy từ thư mục chứa `manage.py`.

```powershell
.\START_SMART_RESTAURANT.bat
```

BAT gọi `scripts/start-local-tunnel.ps1`, kiểm tra hoặc khởi động PostgreSQL, khởi động Daphne cổng 8000, QR Gateway cổng 8001 và Cloudflare Quick Tunnel. Máy cần có `cloudflared` và kết nối Internet để mở tunnel. Script tìm URL công khai, kiểm tra tài nguyên và xuất gói QR hiện hành tại `artifacts/table-qr-current.zip`.

Quick Tunnel có thể đổi địa chỉ sau lần khởi động mới. Dùng URL và gói QR được launcher xác nhận ở lần chạy hiện tại. Token định danh từng bàn được giữ trong PostgreSQL.

Launcher Quick Tunnel hiện còn cấu hình tự xác nhận QR và có thể bật tác vụ bếp trình diễn. Dùng tùy chọn đã có dưới đây nếu cần bếp xác nhận thủ công khi chạy LOCAL.

```powershell
.\START_SMART_RESTAURANT.bat -ManualKitchen
```

Đọc trạng thái được in ra trước khi sử dụng. Nếu cổng 8000 hoặc 8001 đã có tiến trình khác, cần dừng đúng phiên khởi động cũ rồi chạy lại BAT.

## Đường dẫn truy cập

| Người dùng | Đường dẫn LOCAL |
| --- | --- |
| Đăng nhập chung | http://127.0.0.1:8000/login/ |
| Admin và quản lý | http://127.0.0.1:8000/admin-area/login/ |
| Tổng quan Admin | http://127.0.0.1:8000/admin-area/management/ |
| Nhân viên | http://127.0.0.1:8000/staff-area/login/ |
| Công việc nhân viên | http://127.0.0.1:8000/staff-area/staff/ |
| Khách hàng | http://127.0.0.1:8000/ |
| Đặt bàn | http://127.0.0.1:8000/booking/?view=new |
| Đặt bàn của tôi | http://127.0.0.1:8000/booking/?view=mine |

Ba khu vực dùng cookie phiên riêng. Khi thử nhiều vai trò, giữ cùng hostname `127.0.0.1` trong các tab. Website khách hàng qua QR sử dụng địa chỉ HTTPS do launcher cung cấp và giới hạn đường dẫn công khai.

## Kiểm thử

Các lệnh kiểm thử có ghi dữ liệu phải chạy trên database kiểm thử cô lập. Django tạo và quản lý database kiểm thử, tách với database vận hành. Tài khoản PostgreSQL dùng cho kiểm thử cần quyền phù hợp.

```powershell
$env:DB_TEST_NAME = "test_smart_restaurant_acceptance"
.\.venv\Scripts\python.exe manage.py test customers.test_login_workspace --noinput
.\.venv\Scripts\python.exe manage.py test customers.test_deposit customers.test_customer_booking_workspace --noinput
.\.venv\Scripts\python.exe manage.py test --noinput --parallel 1
Remove-Item Env:DB_TEST_NAME
```

Các bài kiểm tra HTTP và Edge dành cho nhóm bàn nằm trong `customers/booking_group_http_acceptance.py`, chạy bằng cách chỉ định module. Nhóm này cần thêm Playwright và Edge để kiểm tra trình duyệt.

```powershell
.\.venv\Scripts\python.exe -m pip install playwright
$env:DB_TEST_NAME = "test_smart_restaurant_http"
.\.venv\Scripts\python.exe manage.py test customers.booking_group_http_acceptance --noinput
Remove-Item Env:DB_TEST_NAME
```

## Kết quả đã xác minh và giới hạn

- Lượt hồi quy tuần tự sau sửa phiên đăng nhập đạt 840 PASS, 0 FAIL, 0 ERROR, 0 SKIP. Log được giữ tại `artifacts/session-full-serial.log`.
- Sau chuẩn hóa nguồn dữ liệu, nhóm kiểm thử tập trung báo cáo, dự báo và gợi ý đạt 38/38. Log nằm tại `artifacts/source-scope-tests-final.log`.
- Sau sửa hiển thị cọc và liên kết đặt bàn, nhóm kiểm thử liên quan đạt 83/83. Log nằm tại `artifacts/booking-links-tests.log`. Mốc 840 là lần hồi quy trước các sửa tập trung này.
- Đã xác minh ba phiên cùng profile Edge qua khởi động lại, 30 lần tải lại và đăng xuất độc lập. Các giao dịch nghiệp vụ dùng fixture hoặc môi trường thử nghiệm an toàn.
- Kiểm tải HTTP nhóm bàn đã chạy ba lượt cho mỗi mức 20, 50 và 100 người dùng. Ở mức 100, mỗi lượt giữ được 20 bàn và từ chối hợp lệ 80 yêu cầu, không đặt trùng. Máy chủ thử giới hạn 24 yêu cầu xử lý đồng thời. Kết quả phản ánh máy và môi trường LOCAL tại thời điểm đo.
- Kết quả dự báo phụ thuộc dữ liệu và độ phù hợp của artifact. Thiếu lịch sử hoặc công thức sẽ làm một số nguyên liệu chưa tính được kế hoạch đầy đủ.
- Chức năng hoàn tiền hiện ghi nhận hoàn tiền hóa đơn đã đối soát. Không có nghiệp vụ hoàn tiền cọc riêng. Chính sách hủy đặt bàn và trạng thái cần đối soát được xử lý theo service hiện hành.
- Chạy mô hình pretrained cần đủ RAM, tài nguyên native tương thích và cache hợp lệ. Các bài kiểm thử FaceID có fixture không thay thế nghiệm thu camera, khuôn mặt thật và điều kiện ánh sáng.
- Giới hạn dung lượng, Internet và địa chỉ Quick Tunnel ảnh hưởng buổi trình diễn. Kiểm tra thông báo sẵn sàng và quét thử QR trên thiết bị thật trước khi sử dụng.

README ghi nhận mã nguồn và bằng chứng hiện có. Việc cập nhật tài liệu lần này không chạy lại bộ kiểm thử hoặc thay đổi dữ liệu nghiệp vụ.
