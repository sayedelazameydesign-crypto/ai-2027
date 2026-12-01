// Unit and output tests for examples/matrix-representation/cpp_example.cpp.
// Includes cpp_example.cpp with main renamed so no example file is modified.

#include <cassert>
#include <iostream>
#include <sstream>
#include <string>
#include <vector>

#define main cpp_example_demo_main
#include "../cpp_example.cpp"
#undef main

namespace {

void test_make_matrix_default_and_custom_start() {
    Matrix m = make_matrix(2, 3);
    Matrix expected = {{1, 2, 3}, {4, 5, 6}};
    assert(m == expected);
    assert(m[1][2] == 6);

    Matrix custom = make_matrix(3, 2, 10);
    Matrix expected_custom = {{10, 11}, {12, 13}, {14, 15}};
    assert(custom == expected_custom);

    Matrix single = make_matrix(1, 1, -5);
    Matrix expected_single = {{-5}};
    assert(single == expected_single);
}

void test_multiply_demo_matrices() {
    Matrix A = make_matrix(2, 3);
    Matrix B = {{1, 0, 1},
                {0, 1, 0},
                {1, 0, 1}};
    Matrix expected = {{4, 2, 4},
                       {10, 5, 10}};
    assert(multiply(A, B) == expected);
}

void test_multiply_identity_and_zero() {
    Matrix A = make_matrix(2, 3);
    Matrix I3 = {{1, 0, 0},
                 {0, 1, 0},
                 {0, 0, 1}};
    Matrix I2 = {{1, 0},
                 {0, 1}};
    assert(multiply(A, I3) == A);
    assert(multiply(I2, A) == A);

    Matrix Z = {{0, 0, 0, 0},
                {0, 0, 0, 0},
                {0, 0, 0, 0}};
    Matrix expected_zero(2, std::vector<int>(4, 0));
    assert(multiply(A, Z) == expected_zero);
}

void test_multiply_rectangular_and_negative_values() {
    Matrix A = {{2, -1},
                {0, 3},
                {-4, 5}};  // 3x2
    Matrix B = {{1, 2, -3, 0},
                {4, -2, 1, 5}};  // 2x4
    Matrix expected = {{-2, 6, -7, -5},
                       {12, -6, 3, 15},
                       {16, -18, 17, 25}};  // 3x4
    assert(multiply(A, B) == expected);
}

void test_demo_main_output() {
    std::ostringstream captured;
    std::streambuf* orig = std::cout.rdbuf(captured.rdbuf());
    int rc = cpp_example_demo_main();
    std::cout.rdbuf(orig);

    assert(rc == 0);
    const std::string expected_output =
        "A:\n"
        "1 2 3 \n"
        "4 5 6 \n"
        "\n"
        "A * B:\n"
        "4 2 4 \n"
        "10 5 10 \n"
        "\n"
        "A[1][2] = 6\n";
    assert(captured.str() == expected_output);
}

}  // namespace

int main() {
    test_make_matrix_default_and_custom_start();
    test_multiply_demo_matrices();
    test_multiply_identity_and_zero();
    test_multiply_rectangular_and_negative_values();
    test_demo_main_output();
    std::cout << "OK: 5 C++ matrix unit tests passed.\n";
    return 0;
}
