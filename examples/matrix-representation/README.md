# تمثيل المصفوفات في الكود (Matrix Representation Examples)

هذا المجلد يحتوي أمثلة عملية لتطبيق قواعد اختيار طريقة تمثيل المصفوفات حسب اللغة وحجم البيانات:

- **Python** → استخدم `NumPy` للحسابات الرياضية على المصفوفات (`python_numpy_example.py`).
- **C++** → استخدم `std::vector<std::vector<T>>` لمصفوفة ثنائية الأبعاد (`cpp_example.cpp`).
- **JavaScript** → مصفوفات متداخلة `[[1,2],[3,4]]`، أو `TypedArray` للبيانات الرقمية الكبيرة (`javascript_example.js`).
- **قاعدة البيانات** → خزّن كل قيمة كسجل مرتبط برقم الصف والعمود بدل حقل واحد ضخم (`sql_storage.sql` + `db_example.py`).

## متى تختار ماذا؟

| الحالة | الاختيار |
|--------|----------|
| مشروع عادي بلغة فيها مصفوفة مدمجة | مصفوفة ثنائية الأبعاد من النوع المدمج |
| عمليات رياضية كثيرة (ضرب، تحويل، تحليل) | مكتبة متخصصة (NumPy…) |
| بيانات رقمية كبيرة في المتصفح/JS | `TypedArray` مسطّح |
| مصفوفة كبيرة أو متغيّرة تُخزَّن في DB | جدول (matrix_id, row, col, value) |

## تشغيل الأمثلة

```bash
# Python + NumPy
pip install numpy
python examples/matrix-representation/python_numpy_example.py

# C++
g++ -std=c++17 examples/matrix-representation/cpp_example.cpp -o matrix && ./matrix

# JavaScript (Node)
node examples/matrix-representation/javascript_example.js

# قاعدة البيانات (SQLite demo)
pip install numpy
python examples/matrix-representation/db_example.py
```

## قبل الدمج — قائمة مراجعة (Reviewer checklist)

قبل دمج أي تغيير على هذه الأمثلة، يتأكد المراجع من الآتي (لا تكتفِ بالـ assertion، بل شغّل فعليًا):

- [ ] **المتطلبات موثّقة**: `numpy` لـ Python، مترجم يدعم C++17 لـ C++، `node` لـ JavaScript، و`sqlite3` (ضمن stdlib) لقاعدة البيانات.
- [ ] **أوامر التشغيل/الاختبار موثّقة وصحيحة** لكل ملف كما في الأعلى، وتعطي ناتجًا ناجحًا.
- [ ] **النتائج المتوقعة مذكورة** وقابلة للتحقق (مثل `A @ A.T = [[14, 32], [32, 77]]` في NumPy، و`A * B = [[4, 2, 4], [10, 5, 10]]` في C++/JS).
- [ ] المثال ما زال متوافقًا مع الإرشادات الأصلية (لا كسر لمبادئ التمثيل حسب اللغة/الحجم).
- [ ] أي مثال جديد أُضيف مع أمر تشغيله في جدول "متى تختار ماذا".
